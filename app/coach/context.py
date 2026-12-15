"""Builds the per-request context: everything the coach should know right now.

It comes in two parts, because unchanged text at the start of a request is billed at the cheap
cached price:
  steady: settings, notes, goals, habits, summaries. Changes now and then; sent in the system prompt.
  live:   the time, commitments, reminders, calendar. Changes every turn; sent after the chat messages.
Anything that changes on most turns belongs in "live", or it makes the rest expensive again.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as dbmod
from app import gcal, places, screentime, tasks, tenant, weather
from app.coach import memory_store
from app.coach.tools import ORIENTATION_STEPS, get_brief_time
from app.models import Commitment, Goal, Habit, HabitLapse, Place, Reminder, Settings, Step, Summary
from app.timeutil import fmt_local, local_now, utcnow

log = logging.getLogger(__name__)

MAX_NOTES_CHARS = 12_000
# Notes the coach rewrites often. They go in the live part so an edit does not reset the cache.
LIVE_NOTES = {"/memories/punchlines.md", "/memories/used-bits.md"}

ORIENTATION_GUIDE = {
    "about_you": "About them: what to call them, time zone (save it with update_settings), work or study, what a normal day looks like.",
    "adhd": "Their ADHD: where it hits hardest, what they have tried, what helped and what did not.",
    "coaching_style": "How to coach them: tone, how hard to push, what makes them shut down.",
    "practical": "Practical: confirm quiet hours (currently {quiet}), one or two check-ins a day at random times, voice replies (currently '{voice}'), crisis contacts for their country, the morning brief time and their town for the weather{calendar}.",
    "first_goals": "First goals: one to three goals, each concrete, with why it matters; agree on what comes next and an if-then commitment for at least one.",
    "habits": "Habits: any habit they want to build or bring back, with a cue and a smallest version.",
}


def orientation_block(settings: Settings) -> str:
    done = set(settings.orientation_done_steps or [])
    lines = [
        "ORIENTATION IS IN PROGRESS. Before regular coaching, run a short, friendly intake. It is a conversation, not a form:",
        "one question at a time, keep it light, and the user can stop and continue later. Save what you learn as you go",
        "(memory notes, settings, goals, habits). Mark covered steps with orientation_progress, and call it with finished=true",
        "when all are covered. If this is the very first message, welcome them, say in two sentences what you will do together",
        "and that the intake takes about ten minutes, then ask the first question.",
        "Steps:",
    ]
    for step in ORIENTATION_STEPS:
        text = ORIENTATION_GUIDE[step].format(quiet=f"{settings.quiet_start}-{settings.quiet_end}", voice=settings.voice_mode, calendar=", and offer to connect Google Calendar" if gcal.offered() else "")
        lines.append(f"[{'x' if step in done else ' '}] {step}: {text}")
    return "\n".join(lines)


async def due_topics(db: AsyncSession, settings: Settings) -> list[str]:
    """Things the coach should bring up soon. Used in every context and by the scheduler."""
    now = utcnow()
    tz = settings.timezone
    topics: list[str] = []
    for habit in (await db.execute(select(Habit).where(Habit.state == "lapsed", Habit.next_nudge_at <= now))).scalars():
        lapse = (await db.execute(
            select(HabitLapse).where(HabitLapse.habit_id == habit.id, HabitLapse.ended_at.is_(None)).order_by(HabitLapse.started_at.desc())
        )).scalars().first()
        since = f" since about {fmt_local(lapse.started_at, tz, with_date=True)[:14]}" if lapse else ""
        topics.append(f"habit_lapse:{habit.id} Habit '{habit.name}' (#{habit.id}) has lapsed{since}. Bring it up gently (habit-restart skill).")
    for habit in (await db.execute(select(Habit).where(Habit.state == "paused", Habit.revisit_at <= now))).scalars():
        topics.append(f"habit_revisit:{habit.id} Paused habit '{habit.name}' (#{habit.id}) is due to be revisited: restart, keep paused with a new date, or retire?")
    for goal in (await db.execute(select(Goal).where(Goal.status == "completed", Goal.next_checkback_at <= now))).scalars():
        topics.append(f"goal_checkback:{goal.id} Check back on completed goal '{goal.title}' (#{goal.id}): is it still holding?")
    stale = now - timedelta(hours=3)
    for c in (await db.execute(select(Commitment).where(Commitment.outcome.is_(None), Commitment.due_at <= stale).order_by(Commitment.due_at))).scalars():
        pending_check = (await db.execute(select(Reminder).where(Reminder.commitment_id == c.id, Reminder.status == "pending"))).scalars().first()
        if pending_check is None:
            topics.append(f"commitment:{c.id} No outcome yet for commitment #{c.id} ({fmt_local(c.due_at, tz)}): {c.plan}")
    return topics


_calendar_cache: dict[tuple[int, str], tuple[float, str]] = {}


async def calendar_block(db: AsyncSession, settings: Settings) -> str:
    import time

    if not gcal.available():
        return "Google Calendar: not set up on this server. Don't offer it."
    key = (tenant.current(), settings.timezone)
    cached = _calendar_cache.get(key)
    if cached and time.monotonic() - cached[0] < 600:
        return cached[1]
    tz = settings.timezone
    start = utcnow()
    end = start + timedelta(hours=48)
    try:
        events = await gcal.list_events(db, start, end)
    except gcal.Expired:
        text = "Google Calendar: the connection has ended. They can connect it again in the app: Settings, Connections. Mention it once, when appointments matter."
    except gcal.NotConnected:
        text = "Google Calendar: not connected. They can do that in the app: Settings, Connections." + ("" if gcal.offered() else " Don't bring it up yourself; only say this if they ask.")
    except Exception:  # calendar trouble must never block a reply
        log.exception("calendar read failed")
        text = "Google Calendar: could not be read right now."
    else:
        if events:
            text = "Calendar, next 48 hours:\n" + "\n".join(gcal.format_event(e, tz) for e in events[:25])
        else:
            text = "Calendar, next 48 hours: nothing scheduled."
    _calendar_cache[key] = (time.monotonic(), text)
    return text


def clear_calendar_cache() -> None:
    _calendar_cache.clear()


async def build_context(db: AsyncSession, settings: Settings) -> tuple[str, str]:
    """Returns (steady, live)."""
    tz = settings.timezone
    now_local = local_now(tz)
    live: list[str] = [f"Now: {now_local.strftime('%A %Y-%m-%d %H:%M')} ({tz})."]
    parts: list[str] = [
        f"Settings: quiet hours {settings.quiet_start}-{settings.quiet_end}; check-ins {settings.checkins_min}-{settings.checkins_max} per day "
        f"between {settings.checkin_window_start} and {settings.checkin_window_end}; {settings.followups} follow-up(s) on an unanswered reminder or check-up, none on a random check-in; voice replies '{settings.voice_mode}'; "
        f"proactive messages {'PAUSED by the user' if settings.paused else 'on'}.",
        "They talk to you in: " + ("Telegram, and maybe the phone app too." if settings.chat_id else "the phone app, not Telegram. It has no commands, and speaks your replies itself, so skip the voice setting."),
        f"Crisis contacts: {settings.crisis_contacts or 'not saved yet (ask during orientation)'}",
    ]
    brief_time = await get_brief_time(db)
    place = await weather.get_place(db)
    parts.append(
        f"Morning brief: {'off' if brief_time == 'off' else 'daily at ' + brief_time}; "
        f"weather place: {place[0] if place else 'not saved yet (ask for their town when it fits)'}."
    )
    if settings.orientation_state != "done":
        parts.append(orientation_block(settings))

    # Memory notes
    notes = await memory_store.all_notes(db)
    if notes:
        blob, live_blob, used = [], [], 0
        for note in notes:
            chunk = f"--- {note.path} ---\n{note.content.strip()}"
            target = live_blob if note.path in LIVE_NOTES else blob
            if used + len(chunk) > MAX_NOTES_CHARS:
                target.append(f"--- {note.path} --- (not shown, view it with the memory tool)")
                continue
            target.append(chunk)
            used += len(chunk)
        if blob:
            parts.append("Memory notes:\n" + "\n".join(blob))
        if live_blob:
            live.append("Memory notes you update often:\n" + "\n".join(live_blob))
    else:
        parts.append("Memory notes: none yet.")

    # Goals
    goals = list((await db.execute(select(Goal).where(Goal.status.in_(["active", "later"])).order_by(Goal.created_at))).scalars())
    active = [g for g in goals if g.status == "active"]
    later = [g for g in goals if g.status == "later"]
    goal_lines = []
    for g in active:
        steps = list((await db.execute(select(Step).where(Step.goal_id == g.id, Step.status == "open").order_by(Step.created_at))).scalars())
        line = f"#{g.id} {g.title}" + (f" | why: {g.why}" if g.why else "") + (f" | done looks like: {g.done_looks_like}" if g.done_looks_like else "")
        if steps:
            line += "\n   open steps: " + "; ".join(f"#{s.id} {s.text}" for s in steps[:6])
        if g.notes:
            line += f"\n   latest notes: {g.notes[-300:]}"
        goal_lines.append(line)
    parts.append("Active goals:\n" + ("\n".join(goal_lines) if goal_lines else "none"))
    parts.append("Later list: " + ("; ".join(f"#{g.id} {g.title}" for g in later) if later else "empty"))
    recent_done = list((await db.execute(select(Goal).where(Goal.status == "completed").order_by(Goal.completed_at.desc()).limit(5))).scalars())
    if recent_done:
        parts.append("Recently completed goals: " + "; ".join(f"#{g.id} {g.title} ({fmt_local(g.completed_at, tz)[:14]})" for g in recent_done))

    # The task list
    todo, done, waiting = await tasks.lists(db, tz)
    live.append("On their task list, first one first:\n" + ("\n".join(tasks.describe(t, tz) for t in todo) if todo else "empty"))
    if done:
        live.append("Checked off today: " + "; ".join(tasks.describe(t, tz) for t in done))
    if waiting:
        live.append("On the list from a later day: " + "; ".join(tasks.describe(t, tz) for t in waiting[:10]))

    # Commitments
    open_c = list((await db.execute(select(Commitment).where(Commitment.outcome.is_(None)).order_by(Commitment.due_at).limit(10))).scalars())
    live.append("Open commitments:\n" + ("\n".join(f"#{c.id} {fmt_local(c.due_at, tz)}: {c.plan}" + (f" (task #{c.task_id})" if c.task_id else "") for c in open_c) if open_c else "none"))

    # Habits
    habits = list((await db.execute(select(Habit).where(Habit.state != "retired").order_by(Habit.id))).scalars())
    if habits:
        lines = []
        for h in habits:
            line = f"#{h.id} {h.name} [{h.state}] {h.times_per_week}x/week, last done {fmt_local(h.last_done_at, tz)}"
            if h.cue:
                line += f" | cue: {h.cue}"
            if h.smallest_version:
                line += f" | smallest: {h.smallest_version}"
            if h.state == "paused" and h.revisit_at:
                line += f" | revisit {fmt_local(h.revisit_at, tz)[:14]}"
            lines.append(line)
        parts.append("Habits:\n" + "\n".join(lines))
    else:
        parts.append("Habits: none yet.")

    # Places
    known = list((await db.execute(select(Place).order_by(Place.id))).scalars())
    if known:
        parts.append("Places their phone notices:\n" + "\n".join(
            f"#{p.id} {p.name} [{p.kind}]" + (f", counts for habit #{p.habit_id}" if p.habit_id else "") + ("" if p.ready else " (not active: they haven't tapped the button there yet)")
            for p in known))
    elif await dbmod.kv_get(db, places.SUPPORTED):
        parts.append("Places their phone notices: none. Their app can do it.")
    else:
        parts.append("Places: their app can't notice places yet. Don't offer it.")

    # Screen time
    watching = await dbmod.kv_get(db, screentime.STATE)
    if watching:
        parts.append(f"Screen time: {watching}. " + ("Their phone tells you when they've been scrolling for a while." if watching == "on" else "They can turn it on in the app: Settings, Connections."))

    # Upcoming reminders
    upcoming = list((await db.execute(
        select(Reminder).where(Reminder.status == "pending", Reminder.kind.in_(["reminder", "commitment", "checkin", "weekly_review"])).order_by(Reminder.due_at).limit(8)
    )).scalars())
    if upcoming:
        live.append("Upcoming scheduled messages:\n" + "\n".join(f"#{r.id} {fmt_local(r.due_at, tz)} [{r.kind}] {r.text[:100]}" + (f" (task #{r.task_id})" if r.task_id else "") for r in upcoming))

    # Due topics
    topics = await due_topics(db, settings)
    if topics:
        live.append("Due to bring up (when it fits; at most one or two at a time):\n" + "\n".join("- " + t.split(" ", 1)[1] for t in topics))

    # Summaries
    dailies = list((await db.execute(select(Summary).where(Summary.kind == "daily").order_by(Summary.period_start.desc()).limit(3))).scalars())
    weekly = (await db.execute(select(Summary).where(Summary.kind == "weekly").order_by(Summary.period_start.desc()).limit(1))).scalars().first()
    if weekly:
        parts.append(f"Last weekly summary (week of {weekly.period_start}):\n{weekly.text}")
    if dailies:
        parts.append("Recent daily summaries:\n" + "\n".join(f"[{d.period_start}] {d.text}" for d in reversed(dailies)))

    live.append(await calendar_block(db, settings))
    return "\n\n".join(parts), "\n\n".join(live)
