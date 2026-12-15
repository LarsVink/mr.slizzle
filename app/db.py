"""Database engine and session helpers.

A session belongs to one user (app.tenant) and is limited to that user's rows here, in one place:
reads, updates and deletes get a "user_id = ..." condition, and new rows get the user's id.
Queries elsewhere therefore don't mention the user. Only system_session() sees everyone.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, with_loader_criteria

from app import tenant
from app.config import config
from app.models import Account, Base, CalendarAuth, KeyValue, Owned, Settings

# A chat turn keeps a connection while Claude is thinking, so allow a fair number of them.
_POOL = {} if config.database_url.startswith("sqlite") else {"pool_size": 10, "max_overflow": 20}


class ScopedSession(Session):
    """The session class whose events below keep users apart."""


def _sessions(engine):
    return async_sessionmaker(engine, expire_on_commit=False, sync_session_class=ScopedSession)


engine = create_async_engine(config.database_url, pool_pre_ping=True, **_POOL)
SessionLocal = _sessions(engine)


def configure(database_url: str) -> None:
    """Point the app at another database (used by tests)."""
    global engine, SessionLocal
    engine = create_async_engine(database_url)
    SessionLocal = _sessions(engine)


@event.listens_for(ScopedSession, "do_orm_execute")
def _only_own_rows(state) -> None:
    info = state.session.info
    if info.get("system"):
        return
    user_id = info.get("user_id")
    if user_id is None:
        if any(issubclass(m.class_, Owned) for m in state.all_mappers):
            raise tenant.NoUser("this session has no user")
        return
    state.statement = state.statement.options(with_loader_criteria(Owned, lambda cls: cls.user_id == user_id, include_aliases=True))


@event.listens_for(ScopedSession, "before_flush")
def _own_new_rows(session, flush_context, instances) -> None:
    system, user_id = session.info.get("system"), session.info.get("user_id")
    for row in [*session.new, *session.dirty, *session.deleted]:
        if not isinstance(row, Owned):
            continue
        if row.user_id is None and user_id is not None:
            row.user_id = user_id
        if row.user_id is None or (not system and row.user_id != user_id):
            raise tenant.NoUser(f"refusing to save a {type(row).__name__} that isn't this user's")


async def init_db() -> None:
    """Create missing tables, move an older single-user database over, and make sure the owner exists."""
    from app import migrate, tasks

    async with engine.begin() as conn:
        await conn.run_sync(migrate.before_create)
        await conn.run_sync(Base.metadata.create_all)
    async with system_session() as db:
        if await db.get(Account, tenant.OWNER_ID) is None:
            owner = Account()
            db.add(owner)
            await db.flush()
            if owner.id != tenant.OWNER_ID:
                raise RuntimeError("the first account must be the owner's")
            await db.commit()
    with tenant.as_user(tenant.OWNER_ID):
        async with session() as db:
            await get_settings(db)
            if await db.get(CalendarAuth, tenant.OWNER_ID) is None:
                db.add(CalendarAuth())
            await db.commit()
    await tasks.adopt_commitments()
    await _fewer_followups()


async def _fewer_followups() -> None:
    """Three follow-ups used to be the default, which was too much. Runs once, so a later choice for three stays."""
    async with system_session() as db:
        if await db.get(KeyValue, (tenant.OWNER_ID, "fewer_followups")):
            return
        await db.execute(update(Settings).where(Settings.followups == 3).values(followups=1))
        db.add(KeyValue(user_id=tenant.OWNER_ID, key="fewer_followups", value="done"))
        await db.commit()


@asynccontextmanager
async def session() -> AsyncIterator[AsyncSession]:
    """A session for the current user's data."""
    async with SessionLocal(info={"user_id": tenant.current_or_none()}) as db:
        yield db


@asynccontextmanager
async def system_session() -> AsyncIterator[AsyncSession]:
    """Sees everyone's rows. Only for signing in, finding whose turn it is, and shared clean-up."""
    async with SessionLocal(info={"system": True}) as db:
        yield db


async def get_settings(db: AsyncSession) -> Settings:
    user_id = db.info.get("user_id")
    if user_id is None:
        raise tenant.NoUser("settings belong to a user")
    settings = await db.get(Settings, user_id)
    if settings is None:
        if user_id != tenant.OWNER_ID:
            raise tenant.NoUser("this account was deleted")  # never bring it back through work that was still running
        settings = Settings(user_id=user_id, timezone=config.default_timezone)
        db.add(settings)
        await db.flush()
    return settings


async def kv_get(db: AsyncSession, key: str, default: str = "") -> str:
    row = await db.get(KeyValue, (db.info.get("user_id"), key))
    return row.value if row else default


async def kv_set(db: AsyncSession, key: str, value: str) -> None:
    row = await db.get(KeyValue, (db.info.get("user_id"), key))
    if row:
        row.value = value
    else:
        db.add(KeyValue(key=key, value=value))


async def first(db: AsyncSession, stmt):
    result = await db.execute(stmt)
    return result.scalars().first()


async def all_rows(db: AsyncSession, stmt) -> list:
    result = await db.execute(stmt)
    return list(result.scalars().all())


__all__ = ["engine", "SessionLocal", "configure", "init_db", "session", "system_session", "get_settings", "kv_get", "kv_set", "first", "all_rows", "select"]
