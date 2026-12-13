"""What guests may use. Signup is open to anyone, and the owner pays for everyone.

Two limits, both adjustable in Railway: messages per guest per day, and what all guests together
may cost per day. The owner has no limit.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from app import db as dbmod
from app import tenant
from app.config import config
from app.models import Account, GuestSpend, UsageDaily
from app.timeutil import local_today, utcnow

DORMANT_AFTER = timedelta(days=14)  # after this long without a word, no check-ins are planned

TOO_MANY = "That's all my thinking for you today. Your reminders still come, and tomorrow I'm fresh again."
TOO_BUSY = "I've got a full house today and ran out of thinking time. Your reminders still come. Try me again tomorrow."

_spend_lock = asyncio.Lock()


def is_guest() -> bool:
    return tenant.current() != tenant.OWNER_ID


async def budget_left() -> bool:
    """Whether today's budget for all guests together still has room."""
    async with dbmod.system_session() as db:
        row = await db.get(GuestSpend, utcnow().date())
    return row is None or row.micro_usd < config.guest_daily_budget_usd * 1_000_000


async def add_spend(usd: float) -> None:
    async with _spend_lock, dbmod.system_session() as db:
        day = utcnow().date()
        row = await db.get(GuestSpend, day)
        if row is None:
            row = GuestSpend(day=day, micro_usd=0)
            db.add(row)
        row.micro_usd += round(usd * 1_000_000)
        await db.commit()


async def count_message() -> str | None:
    """Count a message from the current user. Returns what to say instead of an answer when a limit is reached."""
    user_id = tenant.current()
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        day = local_today(settings.timezone)
        row = await db.get(UsageDaily, (user_id, day))
        if row is None:
            row = UsageDaily(day=day, messages=0, requests=0, input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)
            db.add(row)
        row.messages += 1
        count = row.messages
        await db.commit()
    if not is_guest():
        return None
    if count > config.guest_daily_messages:
        return TOO_MANY
    return None if await budget_left() else TOO_BUSY


async def touch() -> bool:
    """Note that the current user wrote something. Returns whether they were away for long."""
    async with dbmod.system_session() as db:
        account = await db.get(Account, tenant.current())
        if account is None:
            return False
        away = utcnow() - account.last_active_at > DORMANT_AFTER
        account.last_active_at = utcnow()
        await db.commit()
    return away


async def dormant() -> bool:
    """A guest who hasn't written for a long time. Reminders they asked for still go out."""
    if not is_guest():
        return False
    async with dbmod.system_session() as db:
        account = await db.get(Account, tenant.current())
    return account is None or utcnow() - account.last_active_at > DORMANT_AFTER
