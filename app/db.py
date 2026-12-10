"""Database engine and session helpers."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import config
from app.models import Base, CalendarAuth, KeyValue, Settings

engine = create_async_engine(config.database_url, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


def configure(database_url: str) -> None:
    """Point the app at another database (used by tests)."""
    global engine, SessionLocal
    engine = create_async_engine(database_url)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    """Create missing tables. A single-user app with a simple schema; see README for schema changes."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session() as db:
        if await db.get(Settings, 1) is None:
            db.add(Settings(id=1, timezone=config.default_timezone))
        if await db.get(CalendarAuth, 1) is None:
            db.add(CalendarAuth(id=1))
        await db.commit()


@asynccontextmanager
async def session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as db:
        yield db


async def get_settings(db: AsyncSession) -> Settings:
    settings = await db.get(Settings, 1)
    if settings is None:
        settings = Settings(id=1, timezone=config.default_timezone)
        db.add(settings)
        await db.flush()
    return settings


async def kv_get(db: AsyncSession, key: str, default: str = "") -> str:
    row = await db.get(KeyValue, key)
    return row.value if row else default


async def kv_set(db: AsyncSession, key: str, value: str) -> None:
    row = await db.get(KeyValue, key)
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


__all__ = ["engine", "SessionLocal", "configure", "init_db", "session", "get_settings", "kv_get", "kv_set", "first", "all_rows", "select"]
