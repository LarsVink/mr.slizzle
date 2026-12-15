"""The scheduler: sends due reminders and check-ins, follows up, and runs the nightly job.

Reminders live in the database, so nothing is lost on a restart. Run exactly one replica.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import date, datetime, timedelta
from typing import Awaitable, Callable

from sqlalchemy import delete, select, update

from app import db as dbmod
from app import gcal, limits, places, screentime, tasks, tenant, weather
from app.coach import engine
from app.coach.context import due_topics
from app.coach.tools import CHECKBACK_DAYS, get_brief_time
from app.models import (
    AppDevice,
    Checkin,
    Commitment,
    Goal,
    Habit,
    HabitLapse,
    KeyValue,
    Place,
    ProcessedUpdate,
    RecentMessage,
    Reminder,
    Settings,
    Summary,
    Task,
)
from app.timeutil import (
    fmt_local,
    in_quiet_hours,
    local_dt,
    local_now,
    next_quiet_end,
    parse_hhmm,
    to_local,
    to_utc,
    utcnow,
)

log = logging.getLogger(__name__)

TICK_SECONDS = 30
NIGHTLY_LOCAL_HOUR = 3
FOLLOWUP_OFFSETS_MIN = [180, 360, 540, 720, 900]  # minutes after the original message
NOT_CHASED = {"checkin", "weekly_review"}  # no answer to these is fine, so no follow-up
HABIT_NUDGE_SPACING_DAYS = [1, 3, 7, 14]  # after each time a lapsed habit is brought up
MIN_CHECKIN_GAP = timedelta(hours=3)
TOPICS_PER_CHECKIN = 2
BRIEF_QUIET_AFTER = timedelta(minutes=60)  # no random check-in this soon after the morning brief

USERS_AT_ONCE = 5
# Messages he starts himself. Guests don't get these after a long silence or when the day's budget is used up.
OPTIONAL_KINDS = {"brief", "checkin", "weekly_review", "followup", "place", screentime.KIND}

# deliver(text, kind, quick replies) -> True when sent. Set by app.main.
Sender = Callable[[str, str, list[str]], Awaitable[bool]]

state = {"last_tick_at": None, "consecutive_failures": 0, "last_alert_at": None}


async def reachable(db, settings: Settings, kind: str = "checkin") -> bool:
    """Whether a message can get to this user: Telegram, or a phone.

    Check-ins need a phone that shows notifications. Reminders also go to one that doesn't, because
    the user asked for them and finds them in the chat.
    """
    if settings.chat_id is not None:
        return True
    stmt = select(AppDevice.id).limit(1)
    if kind in OPTIONAL_KINDS:
        stmt = stmt.where(AppDevice.push_token.is_not(None))
    return (await db.execute(stmt)).first() is not None


# ------------------------------------------------------------------ planning check-ins


def pick_checkin_times(day: date, settings: Settings, busy: list[tuple[datetime, datetime]], now: datetime, rng: random.Random | None = None) -> list[datetime]:
    """Random check-in times (naive UTC) for a local day: inside the window, apart, outside calendar events."""
    rng = rng or random.Random()
    tz = settings.timezone
    count = rng.randint(settings.checkins_min, max(settings.checkins_min, settings.checkins_max))
    if count <= 0:
        return []
    start = to_utc(local_dt(day, parse_hhmm(settings.checkin_window_start), tz), tz)
    end = to_utc(local_dt(day, parse_hhmm(settings.checkin_window_end), tz), tz)
    start = max(start, now + timedelta(minutes=20))
    if end <= start:
        return []
    span = (end - start).total_seconds()
    gap = MIN_CHECKIN_GAP
    if count > 1 and span < gap.total_seconds() * (count - 1):
        gap = timedelta(seconds=span / count)

    def free(t: datetime) -> bool:
        if in_quiet_hours(t, tz, settings.quiet_start, settings.quiet_end):
            return False
        return all(not (b_start - timedelta(minutes=10) <= t <= b_end + timedelta(minutes=10)) for b_start, b_end in busy)

    for strict in (True, False):
        for _ in range(300):
            times = sorted(start + timedelta(seconds=rng.uniform(0, span)) for _ in range(count))
            if any(b - a < gap for a, b in zip(times, times[1:])):
                continue
            if strict and not all(free(t) for t in times):
                continue
            return [t.replace(microsecond=0) for t in times]
    return [start + timedelta(seconds=span / 2)]


async def plan_checkins_for_day(day: date, now: datetime | None = None, replan: bool = False) -> list[datetime]:
    now = now or utcnow()
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        if not await reachable(db, settings) or await limits.dormant():
            return []
        key = f"planned:{day.isoformat()}"
        if replan:
            await db.execute(update(Reminder).where(Reminder.status == "pending", Reminder.kind.in_(["checkin", "weekly_review"]), Reminder.due_at > now).values(status="cancelled"))
        elif await dbmod.kv_get(db, key):
            return []
        tz = settings.timezone
        busy: list[tuple[datetime, datetime]] = []
        try:
            day_start = to_utc(local_dt(day, parse_hhmm("00:00"), tz), tz)
            events = await gcal.list_events(db, day_start, day_start + timedelta(days=1))
            busy = [(s, e) for s, e in (gcal.event_bounds_utc(ev) for ev in events) if s and e and (e - s) < timedelta(hours=12)]
        except gcal.NotConnected:
            pass
        except Exception:
            log.exception("calendar read for planning failed")
        brief_time = await get_brief_time(db)
        if brief_time != "off":
            brief_at = to_utc(local_dt(day, parse_hhmm(brief_time), tz), tz)
            busy.append((brief_at, brief_at + BRIEF_QUIET_AFTER))
        times = pick_checkin_times(day, settings, busy, now)
        for i, t in enumerate(times):
            kind = "weekly_review" if day.weekday() == 6 and i == len(times) - 1 else "checkin"
            db.add(Reminder(kind=kind, due_at=t, text=f"check-in {i + 1} of {len(times)} today", follow_up=True))
        await dbmod.kv_set(db, key, ",".join(fmt_local(t, tz, with_date=False) for t in times) or "none")
        await db.commit()
        log.info("planned %d check-in(s) for %s", len(times), day)
        return times


# ------------------------------------------------------------------ morning brief


def _day_bounds(day: date, tz: str) -> tuple[datetime, datetime]:
    start = to_utc(local_dt(day, parse_hhmm("00:00"), tz), tz)
    return start, to_utc(local_dt(day + timedelta(days=1), parse_hhmm("00:00"), tz), tz)


async def plan_brief_for_day(day: date, now: datetime | None = None, replan: bool = False) -> datetime | None:
    """Schedule the morning brief for a local day, once. Returns when it is due, or None."""
    now = now or utcnow()
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        if not await reachable(db, settings) or await limits.dormant():
            return None
        key = f"brief:{day.isoformat()}"
        if replan:
            await db.execute(update(Reminder).where(Reminder.status == "pending", Reminder.kind == "brief", Reminder.due_at > now).values(status="cancelled"))
        elif await dbmod.kv_get(db, key):
            return None
        tz = settings.timezone
        brief_time = await get_brief_time(db)
        start, end = _day_bounds(day, tz)
        already = (await db.execute(
            select(Reminder.id).where(Reminder.kind == "brief", Reminder.status.in_(["pending", "sending", "sent"]), Reminder.due_at >= start, Reminder.due_at < end).limit(1)
        )).first()
        due = None
        if brief_time != "off" and not already:
            due = to_utc(local_dt(day, parse_hhmm(brief_time), tz), tz)
            if due > now:
                db.add(Reminder(kind="brief", due_at=due, text="morning brief", follow_up=False))
            else:
                due = None  # that time has passed today; tomorrow's comes with the nightly job
        await dbmod.kv_set(db, key, brief_time)
        await db.commit()
        return due


async def brief_material(db, settings: Settings, now: datetime) -> str:
    """Today's calendar, tasks and weather, gathered right before the brief is written."""
    tz = settings.timezone
    day = to_local(now, tz).date()
    start, end = _day_bounds(day, tz)
    parts = []
    try:
        events = await gcal.list_events(db, start, end)
        parts.append("Calendar today:\n" + ("\n".join(gcal.format_event(e, tz) for e in events) if events else "nothing scheduled"))
    except gcal.NotConnected:
        parts.append("Calendar: Google Calendar is not connected.")
    except Exception:
        log.exception("calendar read for brief failed")
        parts.append("Calendar: could not be read right now.")
    commitments = list((await db.execute(
        select(Commitment).where(Commitment.outcome.is_(None), Commitment.due_at < end).order_by(Commitment.due_at)
    )).scalars())
    todo, _, _ = await tasks.lists(db, tz, now)
    listed = {t.id for t in todo}
    times = {c.task_id: f" | commitment #{c.id} at {fmt_local(c.due_at, tz, with_date=False)}" for c in commitments if c.due_at >= start}
    commitments = [c for c in commitments if c.task_id not in listed]
    today_c = [c for c in commitments if c.due_at >= start]
    overdue = [c for c in commitments if c.due_at < start]
    reminders = list((await db.execute(
        select(Reminder).where(Reminder.status == "pending", Reminder.kind == "reminder", Reminder.due_at >= start, Reminder.due_at < end).order_by(Reminder.due_at)
    )).scalars())
    task_lines = [f"- task {tasks.describe(t, tz)}{times.get(t.id, '')}" for t in todo]
    task_lines += [f"- commitment #{c.id} ({fmt_local(c.due_at, tz, with_date=False)}): {c.plan}" for c in today_c]
    task_lines += [f"- reminder ({fmt_local(r.due_at, tz, with_date=False)}): {r.text}" for r in reminders if r.task_id not in listed]
    parts.append("Tasks today, in the order of their list:\n" + ("\n".join(task_lines) if task_lines else "none planned"))
    if overdue:
        parts.append("Still open from earlier days:\n" + "\n".join(f"- commitment #{c.id}: {c.plan}" for c in overdue[:5]))
    parts.append(await weather.report(db, tz))
    return "\n\n".join(parts)


# ------------------------------------------------------------------ habit lapses


async def detect_lapses(now: datetime | None = None) -> list[str]:
    now = now or utcnow()
    found = []
    async with dbmod.session() as db:
        for habit in (await db.execute(select(Habit).where(Habit.state == "active"))).scalars():
            interval = timedelta(days=7 / max(1, habit.times_per_week))
            reference = habit.last_done_at or habit.created_at
            if now - reference > 2 * interval + timedelta(days=1):
                habit.state = "lapsed"
                habit.state_changed_at = now
                habit.next_nudge_at = now
                habit.nudge_count = 0
                db.add(HabitLapse(habit_id=habit.id, started_at=reference + interval, detected_at=now))
                found.append(habit.name)
        await db.commit()
    return found


async def advance_topics(topics: list[str], now: datetime) -> None:
    """After a check-in brought topics up, space out the next time they come up."""
    async with dbmod.session() as db:
        for topic in topics:
            key = topic.split(" ", 1)[0]
            kind, _, ident = key.partition(":")
            if not ident.isdigit():
                continue
            if kind == "habit_lapse":
                habit = await db.get(Habit, int(ident))
                if habit and habit.state == "lapsed":
                    spacing = HABIT_NUDGE_SPACING_DAYS[min(habit.nudge_count, len(HABIT_NUDGE_SPACING_DAYS) - 1)]
                    habit.nudge_count += 1
                    habit.next_nudge_at = now + timedelta(days=spacing)
            elif kind == "habit_revisit":
                habit = await db.get(Habit, int(ident))
                if habit and habit.state == "paused":
                    habit.revisit_at = now + timedelta(days=7)
            elif kind == "goal_checkback":
                goal = await db.get(Goal, int(ident))
                if goal and goal.status == "completed" and goal.completed_at:
                    goal.checkback_count += 1
                    goal.next_checkback_at = goal.completed_at + timedelta(days=CHECKBACK_DAYS[goal.checkback_count]) if goal.checkback_count < len(CHECKBACK_DAYS) else None
        await db.commit()


# ------------------------------------------------------------------ nightly job


async def nightly(today: date, now: datetime | None = None) -> None:
    now = now or utcnow()
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        tz = settings.timezone
    await write_daily_summary(today - timedelta(days=1), tz)
    if today.weekday() == 0:
        await write_weekly_summary(today - timedelta(days=7), tz)
    async with dbmod.session() as db:
        cutoff = now - timedelta(hours=engine.BUFFER_HOURS)
        await db.execute(delete(RecentMessage).where(RecentMessage.created_at < cutoff))
        await db.execute(delete(Reminder).where(Reminder.status.in_(["sent", "cancelled", "skipped", tasks.PAUSED_BY_TASK]), Reminder.due_at < now - timedelta(days=30)))
        await db.execute(delete(Task).where(Task.status.in_(["done", "removed"]), Task.done_at < now - timedelta(days=30)))
        await db.commit()
    lapsed = await detect_lapses(now)
    if lapsed:
        log.info("lapsed habits: %s", lapsed)
    await plan_brief_for_day(today, now)
    await plan_checkins_for_day(today, now)


async def write_daily_summary(day: date, tz: str) -> None:
    async with dbmod.session() as db:
        if (await db.execute(select(Summary).where(Summary.kind == "daily", Summary.period_start == day))).scalars().first():
            return
        start = to_utc(local_dt(day, parse_hhmm("00:00"), tz), tz)
        end = start + timedelta(days=1)
        rows = list((await db.execute(select(RecentMessage).where(RecentMessage.created_at >= start, RecentMessage.created_at < end).order_by(RecentMessage.created_at))).scalars())
    if not rows:
        return
    transcript = "\n".join(f"{fmt_local(r.created_at, tz, with_date=False)} {'User' if r.role == 'user' else 'Coach'}: {r.text}" for r in rows)
    text = await engine.simple_completion(
        prompt=f"Chat between an ADHD coach and the user on {day}:\n\n{transcript}",
        system_text=(
            "Summarize one day of coaching chat for the coach's long-term memory. 3 to 8 short lines, plain text. "
            "Cover what was discussed, decided, committed to and done; how the user seemed (energy, mood) if clear; "
            "anything to follow up. No small talk, no quotes longer than a few words, no advice."
        ),
    )
    if text:
        async with dbmod.session() as db:
            db.add(Summary(kind="daily", period_start=day, text=text))
            await db.commit()


async def write_weekly_summary(week_start: date, tz: str) -> None:
    async with dbmod.session() as db:
        if (await db.execute(select(Summary).where(Summary.kind == "weekly", Summary.period_start == week_start))).scalars().first():
            return
        dailies = list((await db.execute(
            select(Summary).where(Summary.kind == "daily", Summary.period_start >= week_start, Summary.period_start < week_start + timedelta(days=7)).order_by(Summary.period_start)
        )).scalars())
        from app.coach.tools import ToolContext, get_progress_stats

        settings = await dbmod.get_settings(db)
        stats = await get_progress_stats(ToolContext(db=db, settings=settings), {"days": 7})
    if not dailies:
        return
    text = await engine.simple_completion(
        prompt="Daily summaries:\n" + "\n".join(f"[{d.period_start}] {d.text}" for d in dailies) + f"\n\nNumbers:\n{stats}",
        system_text=(
            "Write a weekly summary for an ADHD coach's long-term memory, 5 to 10 short lines, plain text: progress on goals, "
            "follow-through, habit restarts and gap lengths, recurring obstacles, what helped, and what to focus on next week."
        ),
    )
    if text:
        async with dbmod.session() as db:
            db.add(Summary(kind="weekly", period_start=week_start, text=text))
            await db.commit()


# ------------------------------------------------------------------ sending


def _trigger_text(reminder: Reminder, settings: Settings, topics: list[str], origin: Reminder | None, origin_text: str, material: str = "") -> str:
    tz = settings.timezone
    if reminder.kind == "brief":
        return (
            "Morning brief. Write one short message (about 60 to 120 words) that gets them oriented for today:\n"
            "- the weather in one line, with what it means for them (umbrella, jacket, a good window for a walk);\n"
            "- today's appointments with their times, in order;\n"
            "- what's on their task list. The app already shows the whole list, so with more than three, name the first one and say how many others wait. For reminders and commitments whose time you picked yourself, name the task but not the time, unless their preferences say they want times;\n"
            "- end with the name of the one thing to start with, or a light question about it. Not how to begin.\n"
            "Plain text; a short list is fine here. Skip empty parts rather than saying 'nothing'; on an empty day, just say it's open. "
            "If no weather place is saved, end by asking which town they're in instead. Your personality can show in one line, not more.\n\n"
            + material
        )
    topic_lines = "\n".join("- " + t.split(" ", 1)[1] for t in topics)
    if reminder.kind == "checkin":
        base = (
            f"Scheduled check-in ({reminder.text}). Write a short, friendly check-in message, easy to answer in a few words. "
            "Use the calendar and open commitments to make it fit the moment. Early in the day it can help pick today's one thing; "
            "later it can ask how something is going. Only ask: don't suggest how to begin or give them something to do."
        )
        if settings.orientation_state != "done":
            base += " Orientation is not finished: invite them to continue it where you left off."
        if topics:
            base += "\nBring up, naturally and gently:\n" + topic_lines
        return base
    if reminder.kind == "weekly_review":
        return (
            "Scheduled weekly review. Load the weekly-review skill and call get_progress_stats with days=7. "
            "Open the review with a short message: one real win from the week, and an easy first question. Keep it short."
            + ("\nAlso due:\n" + topic_lines if topics else "")
        )
    if reminder.kind == "followup":
        total = settings.followups
        last = reminder.followup_index >= total
        sent = fmt_local(origin.sent_at, tz, with_date=False) if origin and origin.sent_at else "earlier"
        return (
            f"Follow-up {reminder.followup_index} of {total}. The user has not answered your message from {sent}:\n\"{origin_text}\"\n"
            "Write a follow-up that is shorter and softer than the last message. Do not repeat it; make it easy to answer "
            "(a single word or emoji is fine). No guilt, and don't mention that they haven't answered. Set no new reminder for it."
            + (" This is the last follow-up: make clear it is fine to pick this up later." if last else "")
            + " If the conversation shows it is no longer needed, reply with [[SKIP]]."
        )
    if reminder.kind == "place":
        return (
            f"Their phone noticed that they just arrived at the shop '{reminder.text}'. From their task list and the recent chat, write one short message "
            "with everything they can get at this shop, named plainly, so it reads at a glance while walking in. Only things that clearly fit this shop. "
            "Add quick replies Done, Not yet, Later. Don't explain that you saw where they are. If there is nothing to get here, reply with exactly [[SKIP]]."
        )
    if reminder.kind == screentime.KIND:
        return (
            f"Their phone noticed about {reminder.text} minutes of scrolling in a row, and it is still going on. They asked for a nudge when that happens. "
            "Write one or two short, light sentences: no blame, no lecture, nothing about how much they scroll in general. Name one thing from their list they could do instead, without explaining how to begin. "
            "Add quick replies On it, Later, Not today. You don't know which app it was, so don't guess. "
            "If the chat shows they are resting on purpose, are ill or have a hard day, or you wrote them in the last half hour, reply with exactly [[SKIP]]."
        )
    if reminder.kind == "commitment":
        if reminder.text.startswith("NUDGE"):
            return f"Commitment nudge: it is time for what the user committed to. {reminder.text}\nWrite a short, encouraging nudge: what it is time for, and nothing about how to begin."
        return (
            f"Commitment check: {reminder.text}\nAsk briefly how it went. When they answer, record the outcome. "
            "If the outcome is already recorded or clear from the conversation, reply with [[SKIP]]."
        )
    return (
        f"Reminder due: {reminder.text}\nWrite the reminder message. Short and warm: just what it is about. "
        "If it is a check-back on something they started, ask lightly whether it is done; only then may you add one easy way to begin, if it's the kind of thing that gets stuck. "
        "If the conversation clearly shows it is already done, reply with [[SKIP]]."
    )


def _next_repeat(due: datetime, repeat: str, tz: str) -> datetime | None:
    local = to_local(due, tz)
    if repeat == "daily":
        nxt = local + timedelta(days=1)
    elif repeat == "weekly":
        nxt = local + timedelta(days=7)
    elif repeat == "weekdays":
        nxt = local + timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
    else:
        return None
    return to_utc(local_dt(nxt.date(), local.time().replace(tzinfo=None), tz), tz)


async def _waiting_for_answer(db, now: datetime, tz: str) -> bool:
    """Whether an earlier message today still has no answer. Then a random check-in would only pile on."""
    start, _ = _day_bounds(to_local(now, tz).date(), tz)
    return (await db.execute(
        select(Checkin.id).where(Checkin.answered_at.is_(None), Checkin.sent_at >= start, Checkin.sent_at <= now).limit(1)
    )).first() is not None


async def process_reminder(reminder_id: int, deliver: Sender, now: datetime | None = None) -> str:
    """Handle one claimed reminder. Returns what happened (for logs and tests)."""
    now = now or utcnow()
    async with dbmod.session() as db:
        reminder = await db.get(Reminder, reminder_id)
        settings = await dbmod.get_settings(db)
        tz = settings.timezone

        # schedule the next repeat right away, whatever happens to this one
        if reminder.repeat != "none":
            nxt = _next_repeat(reminder.due_at, reminder.repeat, tz)
            if nxt:
                db.add(Reminder(kind=reminder.kind, due_at=nxt, text=reminder.text, repeat=reminder.repeat, follow_up=reminder.follow_up))
                reminder.repeat = "none"

        if reminder.kind == "visit":  # says nothing, so it doesn't matter whether messages are paused or it's late
            place = await db.get(Place, reminder.place_id)
            counted = place is not None and await places.visited(db, settings, place)
            reminder.status, reminder.sent_at = "sent" if counted else "skipped", now
            await db.commit()
            return "visit checked off" if counted else "visit already counted"
        if reminder.kind == "place" and now - reminder.due_at > 2 * places.FRESH:
            reminder.status = "skipped"
            await db.commit()
            return "too late for the shop"
        if reminder.kind == screentime.KIND and now - reminder.due_at > screentime.FRESH:
            reminder.status = "skipped"
            await db.commit()
            return "too late for scrolling"

        if not await reachable(db, settings, reminder.kind):
            reminder.status = "skipped"
            await db.commit()
            return "no chat yet"

        if reminder.kind in OPTIONAL_KINDS and limits.is_guest() and (await limits.dormant() or not await limits.budget_left()):
            reminder.status = "skipped"
            await db.commit()
            return "guest limit"

        if settings.paused:
            reminder.status = "skipped"
            await db.commit()
            return "paused"

        if reminder.kind == "checkin" and await _waiting_for_answer(db, now, tz):
            reminder.status = "skipped"
            await db.commit()
            return "still waiting for an answer today"

        if in_quiet_hours(now, tz, settings.quiet_start, settings.quiet_end):
            if reminder.kind in ("followup", "place", screentime.KIND):
                reminder.status = "skipped"
                await db.commit()
                return f"{reminder.kind} in quiet hours, dropped"
            reminder.due_at = next_quiet_end(now, tz, settings.quiet_end) + timedelta(minutes=random.randint(0, 20))
            reminder.status = "pending"
            await db.commit()
            return "moved past quiet hours"

        origin: Reminder | None = None
        origin_text = ""
        if reminder.kind == "followup":
            origin = await db.get(Reminder, reminder.chain_id) if reminder.chain_id else None
            replied = origin and origin.sent_at and (await db.execute(
                select(RecentMessage.id).where(RecentMessage.role == "user", RecentMessage.created_at > origin.sent_at).limit(1)
            )).first()
            if origin is None or replied:
                reminder.status = "cancelled"
                await db.commit()
                return "user already answered"
            last = (await db.execute(
                select(RecentMessage).where(RecentMessage.role == "assistant").order_by(RecentMessage.created_at.desc()).limit(1)
            )).scalars().first()
            origin_text = last.text if last else ""

        material = await brief_material(db, settings, now) if reminder.kind == "brief" else ""
        topics: list[str] = []
        if reminder.kind in ("checkin", "weekly_review"):
            all_topics = await due_topics(db, settings)
            order = ["commitment", "habit_lapse", "goal_checkback", "habit_revisit"]
            all_topics.sort(key=lambda t: order.index(t.split(":", 1)[0]) if t.split(":", 1)[0] in order else 99)
            topics = all_topics[:TOPICS_PER_CHECKIN]
        trigger = _trigger_text(reminder, settings, topics, origin, origin_text, material)
        effort = engine.config.deep_effort if reminder.kind == "weekly_review" else None
        await db.commit()

    turn = await engine.run_turn(trigger=trigger, effort=effort)

    async with dbmod.session() as db:
        reminder = await db.get(Reminder, reminder_id)
        settings = await dbmod.get_settings(db)
        if turn.skipped:
            reminder.status = "skipped"
            if reminder.kind == "followup":
                await db.execute(update(Reminder).where(Reminder.chain_id == reminder.chain_id, Reminder.status == "pending").values(status="cancelled"))
            await db.commit()
            return "skipped by coach"
        sent = await deliver(turn.text, reminder.kind, turn.replies)
        if not sent:
            reminder.status = "pending"
            reminder.due_at = utcnow() + timedelta(minutes=5)
            await db.commit()
            return "delivery failed, retry in 5 min"
        reminder.status = "sent"
        reminder.sent_at = utcnow()

        if reminder.follow_up and reminder.kind != "followup":
            # one follow-up chain at a time: a new message replaces older chains
            await db.execute(update(Reminder).where(Reminder.kind == "followup", Reminder.status == "pending").values(status="cancelled"))
            db.add(Checkin(reminder_id=reminder.id, kind=reminder.kind, sent_at=reminder.sent_at, topics=[t.split(" ", 1)[0] for t in topics]))
            if reminder.kind not in NOT_CHASED:
                _add_followup(db, settings, origin_id=reminder.id, origin_sent=reminder.sent_at, index=1)
        elif reminder.kind == "followup" and reminder.followup_index < settings.followups and origin and origin.sent_at:
            _add_followup(db, settings, origin_id=origin.id, origin_sent=origin.sent_at, index=reminder.followup_index + 1)
        await db.commit()

    if topics:
        await advance_topics(topics, utcnow())
    if turn.notes.get("replan_checkins"):
        await replan_today()
    return "sent"


def _add_followup(db, settings: Settings, origin_id: int, origin_sent: datetime, index: int) -> None:
    if index > settings.followups or index > len(FOLLOWUP_OFFSETS_MIN):
        return
    due = origin_sent + timedelta(minutes=FOLLOWUP_OFFSETS_MIN[index - 1])
    if in_quiet_hours(due, settings.timezone, settings.quiet_start, settings.quiet_end):
        return  # would land in quiet hours: let it go rather than wake anyone
    db.add(Reminder(kind="followup", due_at=due, text=f"follow-up {index}", follow_up=False, chain_id=origin_id, followup_index=index))


async def replan_today() -> None:
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        today = local_now(settings.timezone).date()
    await plan_brief_for_day(today, replan=True)
    await plan_checkins_for_day(today, replan=True)


# ------------------------------------------------------------------ loop


async def _users_with_work(now: datetime) -> list[int]:
    """Everyone with something due, or whose nightly job hasn't run today."""
    async with dbmod.system_session() as db:
        users = set((await db.execute(select(Reminder.user_id).where(Reminder.status == "pending", Reminder.due_at <= now).distinct())).scalars())
        done = dict((await db.execute(select(KeyValue.user_id, KeyValue.value).where(KeyValue.key == "nightly_date"))).all())
        for user_id, tz in (await db.execute(select(Settings.user_id, Settings.timezone))).all():
            local = to_local(now, tz)
            if local.hour >= NIGHTLY_LOCAL_HOUR and done.get(user_id) != local.date().isoformat():
                users.add(user_id)
    return sorted(users)


async def tick(deliver: Sender, now: datetime | None = None) -> list[str]:
    """One round for everyone. One user's trouble doesn't hold up the others."""
    now = now or utcnow()
    slots = asyncio.Semaphore(USERS_AT_ONCE)

    async def one(user_id: int) -> list[str]:
        async with slots:
            with tenant.as_user(user_id):
                return await tick_user(deliver, now)

    results = await asyncio.gather(*(one(u) for u in await _users_with_work(now)), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result  # already logged; run_forever counts failures
    return [outcome for result in results for outcome in result]


async def tick_user(deliver: Sender, now: datetime) -> list[str]:
    """The current user's nightly job and due reminders."""
    outcomes = []
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        local = to_local(now, settings.timezone)
        last_nightly = await dbmod.kv_get(db, "nightly_date")
    today = local.date().isoformat()
    if last_nightly != today and local.hour >= NIGHTLY_LOCAL_HOUR:
        async with dbmod.session() as db:
            await dbmod.kv_set(db, "nightly_date", today)
            await db.commit()
        try:
            await nightly(local.date(), now)
        except Exception:
            log.exception("nightly job failed")
            outcomes.append("nightly failed")

    async with dbmod.session() as db:
        due = list((await db.execute(
            select(Reminder.id).where(Reminder.status == "pending", Reminder.due_at <= now).order_by(Reminder.due_at).limit(5)
        )).scalars())
    for reminder_id in due:
        async with dbmod.session() as db:
            claimed = await db.execute(update(Reminder).where(Reminder.id == reminder_id, Reminder.status == "pending").values(status="sending"))
            await db.commit()
        if claimed.rowcount != 1:
            continue
        try:
            outcomes.append(await process_reminder(reminder_id, deliver, now))
        except Exception:
            log.exception("reminder %s failed", reminder_id)
            async with dbmod.session() as db:
                await db.execute(update(Reminder).where(Reminder.id == reminder_id).values(status="pending", due_at=utcnow() + timedelta(minutes=5)))
                await db.commit()
            raise
    return outcomes


async def start_user() -> None:
    """Plan the rest of today for the current user: they just got reachable, or came back after a long time."""
    async with dbmod.session() as db:
        today = local_now((await dbmod.get_settings(db)).timezone).date()
    await plan_brief_for_day(today)
    await plan_checkins_for_day(today)


async def _clean_up() -> None:
    """Shared leftovers that belong to nobody in particular."""
    async with dbmod.system_session() as db:
        await db.execute(delete(ProcessedUpdate).where(ProcessedUpdate.created_at < utcnow() - timedelta(days=7)))
        await db.commit()


async def run_forever(deliver: Sender, alert: Callable[[str], Awaitable[None]]) -> None:
    async with dbmod.system_session() as db:
        # Anything stuck in "sending" from a crash goes back in the queue.
        await db.execute(update(Reminder).where(Reminder.status == "sending").values(status="pending"))
        await db.commit()
    cleaned = None
    while True:
        try:
            if cleaned != utcnow().date():
                await _clean_up()
                cleaned = utcnow().date()
            await tick(deliver)
            state["consecutive_failures"] = 0
        except Exception:
            state["consecutive_failures"] += 1
            log.exception("scheduler tick failed")
            if state["consecutive_failures"] >= 5:
                last = state["last_alert_at"]
                if last is None or utcnow() - last > timedelta(hours=1):
                    state["last_alert_at"] = utcnow()
                    try:
                        await alert("Heads up: my scheduler keeps failing, so reminders may be late. Check the Railway logs.")
                    except Exception:
                        log.exception("alert failed")
        state["last_tick_at"] = utcnow()
        await asyncio.sleep(TICK_SECONDS)
