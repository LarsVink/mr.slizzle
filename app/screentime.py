"""Screen time: a nudge when someone has been scrolling for a while and something is waiting.

The phone does the measuring. Which apps count and what was used stays there; only "about 40 minutes
of scrolling in a row" gets here.
"""

from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app import db as dbmod
from app import tasks
from app.models import Reminder, Settings
from app.timeutil import in_quiet_hours, local_now, to_local, utcnow

KIND = "scrolling"
STATE = "screen_time"  # "on" or "off"; missing when the app doesn't have the feature
NUDGED = "screen_time_nudged"  # {"at": ..., "day": ..., "count": ...}
AGAIN = timedelta(hours=2)
PER_DAY = 3
FRESH = timedelta(minutes=10)  # later than this they have probably moved on


def _free_time(settings: Settings, now) -> bool:
    """Outside the hours for check-ins, scrolling is nobody's business."""
    clock = to_local(now, settings.timezone).strftime("%H:%M")
    return in_quiet_hours(now, settings.timezone, settings.quiet_start, settings.quiet_end) or not settings.checkin_window_start <= clock <= settings.checkin_window_end


async def noticed(db: AsyncSession, settings: Settings, minutes: int) -> bool:
    """The phone saw a long stretch of scrolling. Returns whether he is going to look at it."""
    now = utcnow()
    if settings.paused or await dbmod.kv_get(db, STATE) != "on" or _free_time(settings, now):
        return False
    todo, _, _ = await tasks.lists(db, settings.timezone, now)
    if not todo:
        return False
    today = local_now(settings.timezone).date().isoformat()
    last = json.loads(await dbmod.kv_get(db, NUDGED) or "{}")
    count = last.get("count", 0) if last.get("day") == today else 0
    if count >= PER_DAY or now.timestamp() - last.get("at", 0) < AGAIN.total_seconds():
        return False
    await dbmod.kv_set(db, NUDGED, json.dumps({"at": now.timestamp(), "day": today, "count": count + 1}))
    db.add(Reminder(kind=KIND, due_at=now, text=str(minutes), follow_up=False))
    return True
