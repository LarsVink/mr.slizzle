"""Recording that a habit was done, and taking that back."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Habit, HabitLapse, HabitLog
from app.timeutil import utcnow


async def log(db: AsyncSession, habit: Habit, note: str = "", when: datetime | None = None) -> tuple[HabitLog, str]:
    """Returns the new entry, and what to tell the coach about it. Ends a lapse if there was one."""
    when = when or utcnow()
    entry = HabitLog(habit_id=habit.id, done_at=when, note=note)
    db.add(entry)
    await db.flush()
    if habit.last_done_at is None or when > habit.last_done_at:
        habit.last_done_at = when
    message = f"Logged '{habit.name}'."
    if habit.state in ("lapsed", "paused"):
        lapse = (await db.execute(
            select(HabitLapse).where(HabitLapse.habit_id == habit.id, HabitLapse.ended_at.is_(None)).order_by(HabitLapse.started_at.desc())
        )).scalars().first()
        habit.state = "active"
        habit.state_changed_at = utcnow()
        habit.next_nudge_at = None
        habit.nudge_count = 0
        habit.revisit_at = None
        if lapse:
            lapse.ended_at = when
            lapse.restart_note = note
            gap = (when - lapse.started_at).days
            previous = (await db.execute(
                select(HabitLapse).where(HabitLapse.habit_id == habit.id, HabitLapse.ended_at.is_not(None), HabitLapse.id != lapse.id).order_by(HabitLapse.ended_at.desc())
            )).scalars().first()
            message += f" RESTARTED after a gap of {gap} day(s)."
            if previous:
                prev_gap = (previous.ended_at - previous.started_at).days
                if gap < prev_gap:
                    message += f" That is shorter than the last gap ({prev_gap} days): celebrate this, it is the real progress."
                else:
                    message += f" The last gap was {prev_gap} days. Restarting at all is what counts; look at what helped this time."
        else:
            message += " Restarted."
    return entry, message


async def unlog(db: AsyncSession, log_id: int) -> None:
    """Undo one entry. A lapse that it ended is open again."""
    entry = await db.get(HabitLog, log_id)
    if entry is None:
        return
    habit = await db.get(Habit, entry.habit_id)
    when = entry.done_at
    await db.delete(entry)
    await db.flush()
    if habit is None:
        return
    habit.last_done_at = (await db.execute(
        select(HabitLog.done_at).where(HabitLog.habit_id == habit.id).order_by(HabitLog.done_at.desc()).limit(1)
    )).scalar()
    lapse = (await db.execute(select(HabitLapse).where(HabitLapse.habit_id == habit.id, HabitLapse.ended_at == when))).scalars().first()
    if lapse and habit.state == "active":
        lapse.ended_at, lapse.restart_note = None, ""
        habit.state, habit.state_changed_at, habit.next_nudge_at = "lapsed", utcnow(), utcnow()
