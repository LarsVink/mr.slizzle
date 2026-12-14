"""The task list: one short list that the user checks off and the coach adds to.

Open tasks simply stay on the list, so they are there again the next day. The first one in the order
is the one to start with. Nudges and commitments can belong to a task (task_id); checking the task
off stops them, and undoing that brings them back.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import habits
from app.models import Commitment, Habit, Reminder, Settings, Task
from app.timeutil import fmt_local, local_dt, parse_hhmm, to_local, to_utc, utcnow

log = logging.getLogger(__name__)

MAX_TITLE = 200
PAUSED_BY_TASK = "task_done"  # status of a nudge that was stopped because its task was checked off


def clean(text: str | None) -> str:
    return " ".join((text or "").split())[:MAX_TITLE]


def day_start(day: date, tz: str) -> datetime:
    return to_utc(local_dt(day, parse_hhmm("00:00"), tz), tz)


def _today(tz: str, now: datetime) -> date:
    return to_local(now, tz).date()


async def add(db: AsyncSession, title: str, first_step: str = "", hidden_until: datetime | None = None, place_id: int | None = None) -> Task:
    last = (await db.execute(select(func.max(Task.position)))).scalar() or 0
    task = Task(title=clean(title), first_step=clean(first_step), position=last + 1, hidden_until=hidden_until, place_id=place_id)
    db.add(task)
    await db.flush()
    return task


async def lists(db: AsyncSession, tz: str, now: datetime | None = None) -> tuple[list[Task], list[Task], list[Task]]:
    """(to do now, checked off today, waiting for a later day)"""
    now = now or utcnow()
    rows = list((await db.execute(select(Task).where(Task.status == "open").order_by(Task.position, Task.id))).scalars())
    waiting = [t for t in rows if t.hidden_until and t.hidden_until > now]
    done = list((await db.execute(
        select(Task).where(Task.status == "done", Task.done_at >= day_start(_today(tz, now), tz)).order_by(Task.done_at, Task.id)
    )).scalars())
    return [t for t in rows if t not in waiting], done, waiting


async def _nudges(db: AsyncSession, task: Task, status: str) -> list[Reminder]:
    """Nudges for this task with that status, including follow-ups on ones that were already sent."""
    linked = list((await db.execute(select(Reminder).where(Reminder.task_id == task.id))).scalars())
    followups = list((await db.execute(
        select(Reminder).where(Reminder.kind == "followup", Reminder.status == status, Reminder.chain_id.in_([r.id for r in linked]))
    )).scalars()) if linked else []
    return [r for r in linked if r.status == status] + followups


async def complete(db: AsyncSession, task: Task, now: datetime | None = None, note: str = "") -> str:
    """Returns what to tell the coach about a habit this logged, if any."""
    if task.status == "done":
        return ""
    now = now or utcnow()
    task.status, task.done_at, task.note = "done", now, note
    for nudge in await _nudges(db, task, "pending"):
        nudge.status = PAUSED_BY_TASK
    habit_id = None
    for commitment in (await db.execute(select(Commitment).where(Commitment.task_id == task.id, Commitment.outcome.is_(None)))).scalars():
        commitment.outcome, commitment.resolved_at = "done", now
        habit_id = habit_id or commitment.habit_id
    if habit_id and task.habit_log_id is None and (habit := await db.get(Habit, habit_id)):
        entry, message = await habits.log(db, habit, "checked off on the list", now)
        task.habit_log_id = entry.id
        return message
    return ""


async def reopen(db: AsyncSession, task: Task, now: datetime | None = None) -> None:
    """Undo checking off or removing. Something he put on the list himself after a visit just goes away again."""
    if task.status == "open":
        return
    now = now or utcnow()
    if task.habit_log_id:
        await habits.unlog(db, task.habit_log_id)
        task.habit_log_id = None
    for commitment in (await db.execute(
        select(Commitment).where(Commitment.task_id == task.id, Commitment.outcome.in_(["done", "dropped"]), Commitment.resolved_at == task.done_at)
    )).scalars():
        commitment.outcome = commitment.resolved_at = None
    for nudge in await _nudges(db, task, PAUSED_BY_TASK):
        nudge.status = "pending" if nudge.due_at > now else "skipped"
    if task.automatic:
        task.status = "removed"
        return
    task.status, task.done_at, task.note = "open", None, ""


async def remove(db: AsyncSession, task: Task, now: datetime | None = None) -> None:
    now = now or utcnow()
    for nudge in await _nudges(db, task, "pending"):
        nudge.status = PAUSED_BY_TASK
    await db.execute(update(Commitment).where(Commitment.task_id == task.id, Commitment.outcome.is_(None)).values(outcome="dropped", resolved_at=now))
    task.status, task.done_at = "removed", now


async def start_with(db: AsyncSession, task: Task) -> None:
    first = (await db.execute(select(func.min(Task.position)).where(Task.status == "open"))).scalar() or 0
    task.position = first - 1
    task.hidden_until = None


async def not_before(db: AsyncSession, task: Task, day: date, tz: str) -> None:
    """Keep it off the list until that day, and its nudges too."""
    start = day_start(day, tz)
    task.hidden_until = start
    commitments = list((await db.execute(select(Commitment).where(Commitment.task_id == task.id, Commitment.outcome.is_(None)))).scalars())
    for item in [*(await _nudges(db, task, "pending")), *commitments]:
        if item.due_at >= start:
            continue
        if isinstance(item, Reminder) and item.kind == "followup":
            item.status = "cancelled"
            continue
        local = to_local(item.due_at, tz)  # the same time of day, on that day
        item.due_at = to_utc(local_dt(day, local.time().replace(tzinfo=None), tz), tz)


async def tomorrow(db: AsyncSession, task: Task, tz: str, now: datetime | None = None) -> None:
    await not_before(db, task, _today(tz, now or utcnow()) + timedelta(days=1), tz)


def describe(task: Task, tz: str) -> str:
    """One line for the coach."""
    line = f"#{task.id} {task.title}"
    if task.status == "open" and task.first_step:
        line += f" | first step: {task.first_step}"
    if task.note:
        line += f" ({task.note})"
    if task.status == "open" and task.hidden_until and task.hidden_until > utcnow():
        line += f" | from {fmt_local(task.hidden_until, tz)[:14]}"
    return line


async def adopt_commitments() -> int:
    """Commitments from before there was a task list get a task, so they show up on it. Runs at every start."""
    from app import db as dbmod

    count = 0
    async with dbmod.system_session() as db:
        zones = dict((await db.execute(select(Settings.user_id, Settings.timezone))).all())
        rows = (await db.execute(select(Commitment).where(Commitment.outcome.is_(None), Commitment.task_id.is_(None)).order_by(Commitment.due_at))).scalars()
        for count, c in enumerate(list(rows), 1):
            tz = zones.get(c.user_id, "UTC")
            task = Task(user_id=c.user_id, title=clean(c.plan), position=count, hidden_until=day_start(to_local(c.due_at, tz).date(), tz))
            db.add(task)
            await db.flush()
            c.task_id = task.id
            await db.execute(update(Reminder).where(Reminder.commitment_id == c.id).values(task_id=task.id))
        await db.commit()
    if count:
        log.info("put %d open commitment(s) on the task list", count)
    return count
