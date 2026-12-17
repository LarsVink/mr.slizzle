"""Tools Claude can call, and their handlers.

The tool list is fixed (never rebuilt per request), which keeps the prompt cache warm.
Handlers return a short text result for Claude. A ToolError becomes an is_error result.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as dbmod
from app import gcal, habits, places, tasks, weather
from app.coach import memory_store, skills
from app.models import (
    Checkin,
    Commitment,
    Goal,
    Habit,
    HabitLapse,
    HabitLog,
    MemoryNote,
    Place,
    Reminder,
    Settings,
    Step,
    Summary,
    Task,
)
from app.timeutil import fmt_local, is_valid_timezone, local_today, parse_user_datetime, to_local, utcnow

MAX_ACTIVE_GOALS = 3
CHECKBACK_DAYS = [7, 21, 60]  # after completion: about 1 week, 3 weeks, 2 months
ORIENTATION_STEPS = ["about_you", "adhd", "coaching_style", "practical", "first_goals", "habits"]
BRIEF_KEY = "brief_time"  # "HH:MM" local, or "off"
DEFAULT_BRIEF_TIME = "08:15"


async def get_brief_time(db: AsyncSession) -> str:
    return await dbmod.kv_get(db, BRIEF_KEY, DEFAULT_BRIEF_TIME)


class ToolError(Exception):
    pass


@dataclass
class ToolContext:
    db: AsyncSession
    settings: Settings
    # Facts the caller may want after the turn (e.g. a calendar link to send).
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def tz(self) -> str:
        return self.settings.timezone


Handler = Callable[[ToolContext, dict], Awaitable[str]]


def _when(ctx: ToolContext, value: str | None, field_name: str):
    if not value:
        raise ToolError(f"{field_name} is required (ISO 8601 local time, e.g. 2026-12-11T15:00).")
    try:
        return parse_user_datetime(value, ctx.tz)
    except ValueError as exc:
        raise ToolError(f"Could not read {field_name} '{value}': use ISO 8601 local time like 2026-12-11T15:00.") from exc


async def _goal(ctx: ToolContext, goal_id) -> Goal:
    goal = await ctx.db.get(Goal, int(goal_id))
    if goal is None:
        raise ToolError(f"No goal with id {goal_id}.")
    return goal


async def _habit(ctx: ToolContext, habit_id) -> Habit:
    habit = await ctx.db.get(Habit, int(habit_id))
    if habit is None:
        raise ToolError(f"No habit with id {habit_id}.")
    return habit


async def _task(ctx: ToolContext, task_id) -> Task:
    task = await ctx.db.get(Task, int(task_id or 0))
    if task is None:
        raise ToolError(f"No task with id {task_id}.")
    return task


async def _place(ctx: ToolContext, place_id) -> Place:
    place = await ctx.db.get(Place, int(place_id or 0))
    if place is None:
        raise ToolError(f"No place with id {place_id}.")
    return place


async def _count_active_goals(ctx: ToolContext, exclude_id: int | None = None) -> int:
    stmt = select(func.count()).select_from(Goal).where(Goal.status == "active")
    if exclude_id is not None:
        stmt = stmt.where(Goal.id != exclude_id)
    return (await ctx.db.execute(stmt)).scalar_one()


# ---------------------------------------------------------------- skills and memory


async def read_skill(ctx: ToolContext, args: dict) -> str:
    try:
        return skills.read_skill(args.get("name", ""))
    except KeyError as exc:
        raise ToolError(str(exc)) from exc


async def memory(ctx: ToolContext, args: dict) -> str:
    try:
        return await memory_store.execute(ctx.db, args)
    except memory_store.MemoryError_ as exc:
        raise ToolError(str(exc)) from exc
    except KeyError as exc:
        raise ToolError(f"Missing field {exc} for memory command '{args.get('command')}'.") from exc


async def search_memory(ctx: ToolContext, args: dict) -> str:
    query = (args.get("query") or "").strip().lower()
    if not query:
        raise ToolError("query is required.")
    words = [w for w in query.split() if len(w) > 2] or [query]
    summary_hits = []
    for summary in (await ctx.db.execute(select(Summary).order_by(Summary.period_start.desc()))).scalars():
        text = summary.text.lower()
        if any(w in text for w in words):
            summary_hits.append(f"[{summary.kind} {summary.period_start}] {summary.text}")
        if len(summary_hits) >= 8:
            break
    note_hits = []
    for note in (await ctx.db.execute(select(MemoryNote))).scalars():
        if any(w in note.content.lower() or w in note.path.lower() for w in words):
            note_hits.append(note.path)
    goal_hits = []
    for goal in (await ctx.db.execute(select(Goal))).scalars():
        blob = f"{goal.title} {goal.why} {goal.notes}".lower()
        if any(w in blob for w in words):
            goal_hits.append(f"goal #{goal.id} [{goal.status}] {goal.title}")
    parts = []
    if summary_hits:
        parts.append("Summaries:\n" + "\n\n".join(summary_hits))
    if note_hits:
        parts.append("Memory notes mentioning it (view them with the memory tool): " + ", ".join(note_hits))
    if goal_hits:
        parts.append("Goals: " + "; ".join(goal_hits))
    return "\n\n".join(parts) if parts else "Nothing found."


# ---------------------------------------------------------------- goals and steps


async def create_goal(ctx: ToolContext, args: dict) -> str:
    title = (args.get("title") or "").strip()
    if not title:
        raise ToolError("title is required.")
    status = args.get("status", "active")
    if status not in ("active", "later"):
        raise ToolError("status must be 'active' or 'later'.")
    if status == "active" and await _count_active_goals(ctx) >= MAX_ACTIVE_GOALS:
        raise ToolError(f"There are already {MAX_ACTIVE_GOALS} active goals. Save this one with status 'later', or complete or move an active goal first.")
    goal = Goal(title=title, why=args.get("why", ""), done_looks_like=args.get("done_looks_like", ""), status=status)
    ctx.db.add(goal)
    await ctx.db.flush()
    return f"Created goal #{goal.id} ({status}): {goal.title}"


async def update_goal(ctx: ToolContext, args: dict) -> str:
    goal = await _goal(ctx, args.get("goal_id"))
    for key in ("title", "why", "done_looks_like"):
        if args.get(key) is not None:
            setattr(goal, key, args[key])
    if args.get("note"):
        stamp = fmt_local(utcnow(), ctx.tz)
        goal.notes = (goal.notes + f"\n[{stamp}] {args['note']}").strip()
    status = args.get("status")
    if status and status != goal.status:
        if status not in ("active", "later", "completed", "dropped"):
            raise ToolError("status must be active, later, completed or dropped.")
        if status == "active" and await _count_active_goals(ctx, exclude_id=goal.id) >= MAX_ACTIVE_GOALS:
            raise ToolError(f"There are already {MAX_ACTIVE_GOALS} active goals. Move one to 'later' or complete it first.")
        goal.status = status
        if status == "completed":
            now = utcnow()
            goal.completed_at = now
            goal.checkback_count = 0
            goal.next_checkback_at = now + timedelta(days=CHECKBACK_DAYS[0])
            return (
                f"Goal #{goal.id} marked completed. Check-backs are scheduled (about 1 week, 3 weeks and 2 months). "
                "Now name what made it work, save that to memory, and propose one or two next goals (from the later list, the profile, or patterns). The user chooses."
            )
        if status == "active":
            goal.next_checkback_at = None
    return f"Updated goal #{goal.id}."


async def record_goal_checkback(ctx: ToolContext, args: dict) -> str:
    goal = await _goal(ctx, args.get("goal_id"))
    holding = bool(args.get("still_holding"))
    stamp = fmt_local(utcnow(), ctx.tz)
    goal.notes = (goal.notes + f"\n[{stamp}] Check-back: {'still holding' if holding else 'slipped'}. {args.get('note', '')}").strip()
    if not holding:
        if await _count_active_goals(ctx) >= MAX_ACTIVE_GOALS:
            goal.status = "later"
            goal.next_checkback_at = None
            return f"Recorded. Goal #{goal.id} moved to the later list (3 goals already active). Offer a small restart step when there is room."
        goal.status = "active"
        goal.next_checkback_at = None
        return f"Recorded. Goal #{goal.id} reopened. Agree on one small restart step."
    return f"Recorded that goal #{goal.id} still holds."


async def list_goals(ctx: ToolContext, args: dict) -> str:
    status = args.get("status", "all")
    stmt = select(Goal).order_by(Goal.created_at)
    if status != "all":
        stmt = stmt.where(Goal.status == status)
    goals = list((await ctx.db.execute(stmt)).scalars())
    if not goals:
        return "No goals."
    lines = []
    for g in goals:
        line = f"#{g.id} [{g.status}] {g.title}"
        if g.completed_at:
            line += f" (completed {fmt_local(g.completed_at, ctx.tz)})"
        if g.notes:
            line += f"\n   notes: {g.notes[-400:]}"
        lines.append(line)
    return "\n".join(lines)


async def add_step(ctx: ToolContext, args: dict) -> str:
    goal = await _goal(ctx, args.get("goal_id"))
    text = (args.get("text") or "").strip()
    if not text:
        raise ToolError("text is required.")
    step = Step(goal_id=goal.id, text=text)
    ctx.db.add(step)
    await ctx.db.flush()
    return f"Added step #{step.id} to goal #{goal.id}."


async def update_step(ctx: ToolContext, args: dict) -> str:
    step = await ctx.db.get(Step, int(args.get("step_id", 0)))
    if step is None:
        raise ToolError(f"No step with id {args.get('step_id')}.")
    if args.get("text"):
        step.text = args["text"]
    status = args.get("status")
    if status:
        if status not in ("open", "done", "dropped"):
            raise ToolError("status must be open, done or dropped.")
        step.status = status
        step.done_at = utcnow() if status == "done" else None
    return f"Updated step #{step.id}."


# ---------------------------------------------------------------- the task list


def _day(ctx: ToolContext, value: str):
    """A local date, or None when it is today or earlier."""
    day = to_local(_when(ctx, value, "not_before"), ctx.tz).date()
    return day if day > local_today(ctx.tz) else None


async def add_task(ctx: ToolContext, args: dict) -> str:
    title = tasks.clean(args.get("title"))
    if not title:
        raise ToolError("title is required.")
    todo, _, waiting = await tasks.lists(ctx.db, ctx.tz)
    same = next((t for t in todo + waiting if t.title.lower() == title.lower()), None)
    if same:
        raise ToolError(f"That is already on the list as task #{same.id}. Change it with update_task if needed.")
    place = await _place(ctx, args["place_id"]) if args.get("place_id") else None
    day = _day(ctx, args["not_before"]) if args.get("not_before") else None
    task = await tasks.add(ctx.db, title, args.get("first_step", ""), tasks.day_start(day, ctx.tz) if day else None, place.id if place else None)
    if args.get("start_with_this"):
        hidden = task.hidden_until
        await tasks.start_with(ctx.db, task)
        task.hidden_until = hidden
    return f"Task #{task.id} is on the list" + (f" from {day}." if day else ".")


async def update_task(ctx: ToolContext, args: dict) -> str:
    task = await _task(ctx, args.get("task_id"))
    extra = ""
    if args.get("title"):
        task.title = tasks.clean(args["title"])
    if args.get("first_step") is not None:
        task.first_step = tasks.clean(args["first_step"])
    if args.get("place_id"):
        task.place_id = (await _place(ctx, args["place_id"])).id
    status = args.get("status")
    if status == "done":
        extra = await tasks.complete(ctx.db, task)
    elif status == "open":
        await tasks.reopen(ctx.db, task)
    elif status == "removed":
        await tasks.remove(ctx.db, task)
    elif status:
        raise ToolError("status must be done, open or removed.")
    if args.get("start_with_this"):
        await tasks.start_with(ctx.db, task)
    if args.get("not_before"):
        day = _day(ctx, args["not_before"])
        if day:
            await tasks.not_before(ctx.db, task, day, ctx.tz)
        else:
            task.hidden_until = None
    return f"Updated task #{task.id}. {extra}".strip()


# ---------------------------------------------------------------- places


async def save_place(ctx: ToolContext, args: dict) -> str:
    name = " ".join((args.get("name") or "").split())[:60]
    kind = args.get("kind")
    if not name or kind not in ("visit", "shop"):
        raise ToolError("name is required, and kind must be visit or shop.")
    if not await dbmod.kv_get(ctx.db, places.SUPPORTED):
        raise ToolError("Their app can't notice places yet: it needs the newest version. Nothing was saved.")
    habit = await _habit(ctx, args["habit_id"]) if args.get("habit_id") else None
    place = await places.by_name(ctx.db, name)
    if place is None:
        place = Place(name=name, kind=kind)
        ctx.db.add(place)
    place.kind, place.habit_id, place.ready, place.asked_at = kind, habit.id if habit else place.habit_id, False, utcnow()
    await ctx.db.flush()
    return (
        f"Place #{place.id} '{name}' is noted. A button now appears under your message in the app; they tap it while they are standing there, "
        "and the phone asks for location permission. It only works once they have done that. Tell them in a few words to tap it when they are at the place."
    )


async def forget_place(ctx: ToolContext, args: dict) -> str:
    place = await _place(ctx, args.get("place_id"))
    await places.forget(ctx.db, place)
    return f"Forgot '{place.name}'. The phone stops noticing it the next time the app opens."


# ---------------------------------------------------------------- commitments


async def create_commitment(ctx: ToolContext, args: dict) -> str:
    plan = (args.get("plan") or "").strip()
    if not plan:
        raise ToolError("plan is required: an if-then plan with a time, e.g. 'At 14:00, after lunch, I open the document and write the heading.'")
    due = _when(ctx, args.get("due_at"), "due_at")
    if due < utcnow() - timedelta(minutes=5):
        raise ToolError("due_at is in the past.")
    goal_id = args.get("goal_id")
    habit_id = args.get("habit_id")
    if goal_id:
        await _goal(ctx, goal_id)
    if habit_id:
        await _habit(ctx, habit_id)
    day = to_local(due, ctx.tz).date()
    if args.get("task_id"):
        task = await _task(ctx, args["task_id"])
        if task.status != "open":
            raise ToolError(f"Task #{task.id} is not open any more.")
    else:
        start = tasks.day_start(day, ctx.tz) if day > local_today(ctx.tz) else None
        task = await tasks.add(ctx.db, args.get("title") or plan, args.get("first_step", ""), start)
    commitment = Commitment(
        plan=plan, due_at=due, goal_id=int(goal_id) if goal_id else None, habit_id=int(habit_id) if habit_id else None, task_id=task.id
    )
    ctx.db.add(commitment)
    await ctx.db.flush()
    nudge = args.get("nudge", True)
    check_after = int(args.get("check_after_minutes", 90))
    if nudge:
        ctx.db.add(Reminder(kind="commitment", due_at=due, text=f"NUDGE for commitment #{commitment.id}: {plan}", follow_up=False, commitment_id=commitment.id, task_id=task.id))
    ctx.db.add(Reminder(kind="commitment", due_at=due + timedelta(minutes=max(15, check_after)), text=f"CHECK how commitment #{commitment.id} went: {plan}", follow_up=True, commitment_id=commitment.id, task_id=task.id))
    when = fmt_local(due, ctx.tz)
    return f"Commitment #{commitment.id} saved for {when}, as task #{task.id} on the list. " + ("A nudge goes out then, " if nudge else "") + f"a check {check_after} minutes later."


async def record_outcome(ctx: ToolContext, args: dict) -> str:
    commitment = await ctx.db.get(Commitment, int(args.get("commitment_id", 0)))
    if commitment is None:
        raise ToolError(f"No commitment with id {args.get('commitment_id')}.")
    outcome = args.get("outcome")
    if outcome not in ("done", "partly", "not_done", "rescheduled"):
        raise ToolError("outcome must be done, partly, not_done or rescheduled.")
    extra = ""
    task = await ctx.db.get(Task, commitment.task_id) if commitment.task_id else None
    commitment.obstacle = args.get("obstacle", "") or commitment.obstacle
    if outcome == "done" and task and task.status != "removed":
        # Also settles the commitment, its nudges and its habit, unless the user checked it off before.
        extra = " " + await tasks.complete(ctx.db, task)
        if commitment.outcome != "done":
            commitment.outcome, commitment.resolved_at = "done", utcnow()
    else:
        counted = commitment.outcome in ("done", "partly")
        commitment.outcome, commitment.resolved_at = outcome, utcnow()
        for reminder in (await ctx.db.execute(select(Reminder).where(Reminder.commitment_id == commitment.id, Reminder.status == "pending"))).scalars():
            reminder.status = "cancelled"
        if commitment.habit_id and outcome in ("done", "partly") and not counted:
            extra = " " + await _log_habit(ctx, await _habit(ctx, commitment.habit_id), "via commitment")
        if task and task.status == "open":
            extra += f" Task #{task.id} stays on the list."
    if outcome == "not_done":
        extra += " Not done is information, not failure: find what got in the way and make the next step smaller or move the time."
    return f"Recorded outcome '{outcome}' for commitment #{commitment.id}.{extra.rstrip()}"


# ---------------------------------------------------------------- habits


async def create_habit(ctx: ToolContext, args: dict) -> str:
    name = (args.get("name") or "").strip()
    if not name:
        raise ToolError("name is required.")
    per_week = int(args.get("times_per_week", 7))
    if not 1 <= per_week <= 14:
        raise ToolError("times_per_week must be between 1 and 14.")
    habit = Habit(
        name=name,
        why=args.get("why", ""),
        times_per_week=per_week,
        cue=args.get("cue", ""),
        smallest_version=args.get("smallest_version", ""),
        last_done_at=None,
    )
    ctx.db.add(habit)
    await ctx.db.flush()
    return f"Created habit #{habit.id}: {name}, {per_week}x per week."


async def update_habit(ctx: ToolContext, args: dict) -> str:
    habit = await _habit(ctx, args.get("habit_id"))
    for key in ("name", "why", "cue", "smallest_version"):
        if args.get(key) is not None:
            setattr(habit, key, args[key])
    if args.get("times_per_week") is not None:
        habit.times_per_week = max(1, min(14, int(args["times_per_week"])))
    return f"Updated habit #{habit.id}."


async def _log_habit(ctx: ToolContext, habit: Habit, note: str = "", when=None) -> str:
    return (await habits.log(ctx.db, habit, note, when))[1]


async def log_habit(ctx: ToolContext, args: dict) -> str:
    habit = await _habit(ctx, args.get("habit_id"))
    when = _when(ctx, args["when"], "when") if args.get("when") else None
    return await _log_habit(ctx, habit, args.get("note", ""), when)


async def set_habit_state(ctx: ToolContext, args: dict) -> str:
    habit = await _habit(ctx, args.get("habit_id"))
    state = args.get("state")
    if state not in ("active", "paused", "retired"):
        raise ToolError("state must be active, paused or retired. Lapses are detected automatically; only the user can decide to pause or retire.")
    if not args.get("user_decided"):
        raise ToolError("Only change a habit's state when the user has clearly decided it in this conversation. Set user_decided=true only then.")
    habit.state = state
    habit.state_changed_at = utcnow()
    habit.next_nudge_at = None
    if state == "paused":
        revisit = args.get("revisit_date")
        habit.revisit_at = _when(ctx, revisit, "revisit_date") if revisit else utcnow() + timedelta(days=14)
        return f"Paused '{habit.name}'. It comes back up on {fmt_local(habit.revisit_at, ctx.tz)}."
    if state == "retired":
        return f"Retired '{habit.name}'. It stays in the history but will not be brought up again."
    habit.revisit_at = None
    return f"'{habit.name}' is active again."


async def list_habits(ctx: ToolContext, args: dict) -> str:
    habits = list((await ctx.db.execute(select(Habit).order_by(Habit.id))).scalars())
    if not habits:
        return "No habits."
    lines = []
    for h in habits:
        lapses = list((await ctx.db.execute(select(HabitLapse).where(HabitLapse.habit_id == h.id).order_by(HabitLapse.started_at))).scalars())
        gaps = [((l.ended_at or utcnow()) - l.started_at).days for l in lapses]
        lines.append(
            f"#{h.id} {h.name} [{h.state}] {h.times_per_week}x/week, last done {fmt_local(h.last_done_at, ctx.tz)}; "
            f"gaps so far (days): {gaps or 'none'}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------- reminders


async def set_reminder(ctx: ToolContext, args: dict) -> str:
    text = (args.get("text") or "").strip()
    if not text:
        raise ToolError("text is required: what the reminder is about.")
    due = _when(ctx, args.get("due_at"), "due_at")
    if due < utcnow() - timedelta(minutes=1):
        raise ToolError("due_at is in the past.")
    repeat = args.get("repeat", "none")
    if repeat not in ("none", "daily", "weekdays", "weekly"):
        raise ToolError("repeat must be none, daily, weekdays or weekly.")
    task = await _task(ctx, args["task_id"]) if args.get("task_id") else None
    if task and task.status != "open":
        raise ToolError(f"Task #{task.id} is not open any more.")
    reminder = Reminder(
        kind="reminder", due_at=due, text=text, repeat=repeat, follow_up=bool(args.get("follow_up", True)),
        task_id=task.id if task and repeat == "none" else None,  # checking off a task once shouldn't end a repeating reminder
    )
    ctx.db.add(reminder)
    await ctx.db.flush()
    return f"Reminder #{reminder.id} set for {fmt_local(due, ctx.tz)}" + (f", repeating {repeat}." if repeat != "none" else ".")


async def list_reminders(ctx: ToolContext, args: dict) -> str:
    rows = list((await ctx.db.execute(
        select(Reminder).where(Reminder.status == "pending", Reminder.kind.not_in(["followup", "visit", "place", "scrolling"])).order_by(Reminder.due_at).limit(30)
    )).scalars())
    if not rows:
        return "No upcoming reminders."
    return "\n".join(f"#{r.id} {fmt_local(r.due_at, ctx.tz)} [{r.kind}{', ' + r.repeat if r.repeat != 'none' else ''}] {r.text[:120]}" for r in rows)


async def cancel_reminder(ctx: ToolContext, args: dict) -> str:
    reminder = await ctx.db.get(Reminder, int(args.get("reminder_id", 0)))
    if reminder is None or reminder.status != "pending":
        raise ToolError(f"No pending reminder with id {args.get('reminder_id')}.")
    reminder.status = "cancelled"
    return f"Cancelled reminder #{reminder.id}."


async def snooze_reminder(ctx: ToolContext, args: dict) -> str:
    reminder = await ctx.db.get(Reminder, int(args.get("reminder_id", 0)))
    if reminder is None or reminder.status != "pending":
        raise ToolError(f"No pending reminder with id {args.get('reminder_id')}.")
    minutes = int(args.get("minutes", 30))
    reminder.due_at = max(reminder.due_at, utcnow()) + timedelta(minutes=minutes)
    return f"Snoozed reminder #{reminder.id} to {fmt_local(reminder.due_at, ctx.tz)}."


# ---------------------------------------------------------------- calendar


async def get_calendar_events(ctx: ToolContext, args: dict) -> str:
    start = _when(ctx, args.get("start"), "start")
    end = _when(ctx, args.get("end"), "end")
    try:
        events = await gcal.list_events(ctx.db, start, end)
    except gcal.NotConnected:
        raise ToolError("Google Calendar is not connected. Offer the user the connect link (get_calendar_connect_link).")
    if not events:
        return "No events in that range."
    return "\n".join(gcal.format_event(e, ctx.tz) for e in events)


async def get_weather(ctx: ToolContext, args: dict) -> str:
    days = int(args.get("days") or 1)
    return await weather.report(ctx.db, ctx.tz, days)


async def create_calendar_block(ctx: ToolContext, args: dict) -> str:
    if not args.get("user_confirmed"):
        raise ToolError("Propose the block in chat first (title and time) and only call this after the user says yes, with user_confirmed=true.")
    title = (args.get("title") or "").strip()
    start = _when(ctx, args.get("start"), "start")
    end = _when(ctx, args.get("end"), "end")
    if end <= start:
        raise ToolError("end must be after start.")
    rule = words = ""
    if args.get("repeat", "none") != "none":
        try:
            until = to_local(_when(ctx, args["until"], "until"), ctx.tz).date() if args.get("until") else None
            rule, words = gcal.repeat_rule(
                start, ctx.tz, args["repeat"], int(args.get("every") or 1), args.get("days"), bool(args.get("same_weekday")), until, args.get("times"),
            )
        except ValueError as exc:
            raise ToolError(f"Nothing was added: {exc}.") from exc
    elif int(args.get("every") or 1) > 1 or any(args.get(key) for key in ("days", "same_weekday", "until", "times")):
        raise ToolError("Nothing was added: say how it repeats with repeat.")
    try:
        link = await gcal.create_event(ctx.db, title, start, end, ctx.tz, args.get("description", ""), rule)
    except gcal.NotConnected:
        raise ToolError("Google Calendar is not connected. Offer the user the connect link (get_calendar_connect_link).")
    return f"Added '{title}' to the calendar, {fmt_local(start, ctx.tz)} to {fmt_local(end, ctx.tz, with_date=False)}{', ' + words if words else ''}. {link or ''}".strip()


async def get_calendar_connect_link(ctx: ToolContext, args: dict) -> str:
    try:
        url = await gcal.start_auth(ctx.db, gcal.LINK)
    except gcal.NotConfigured as exc:
        raise ToolError(str(exc))
    return f"Connect link (valid for one use): {url}"


# ---------------------------------------------------------------- stats, settings, orientation


async def get_progress_stats(ctx: ToolContext, args: dict) -> str:
    days = max(1, min(90, int(args.get("days", 7))))
    since = utcnow() - timedelta(days=days)
    commitments = list((await ctx.db.execute(select(Commitment).where(Commitment.due_at >= since, Commitment.due_at <= utcnow()))).scalars())
    counts: dict[str, int] = {}
    for c in commitments:
        counts[c.outcome or "no answer yet"] = counts.get(c.outcome or "no answer yet", 0) + 1
    obstacles = [c.obstacle for c in commitments if c.obstacle]
    checkins = list((await ctx.db.execute(select(Checkin).where(Checkin.sent_at >= since))).scalars())
    answered = sum(1 for c in checkins if c.answered_at)
    habit_lines = []
    for h in (await ctx.db.execute(select(Habit).where(Habit.state != "retired"))).scalars():
        done = (await ctx.db.execute(select(func.count()).select_from(HabitLog).where(HabitLog.habit_id == h.id, HabitLog.done_at >= since))).scalar_one()
        expected = round(h.times_per_week * days / 7)
        lapses = list((await ctx.db.execute(select(HabitLapse).where(HabitLapse.habit_id == h.id).order_by(HabitLapse.started_at))).scalars())
        gaps = [((l.ended_at or utcnow()) - l.started_at).days for l in lapses]
        habit_lines.append(f"- {h.name} [{h.state}]: {done} of about {expected} in {days} days; all gaps so far in days, oldest first: {gaps or 'none'}")
    completed = list((await ctx.db.execute(select(Goal).where(Goal.completed_at >= since))).scalars())
    out = [
        f"Last {days} days:",
        f"Commitments: {len(commitments)} due; " + (", ".join(f"{k}: {v}" for k, v in counts.items()) or "none"),
        f"Obstacles named: {'; '.join(obstacles[-8:]) or 'none'}",
        f"Check-ins: {len(checkins)} sent, {answered} answered",
        f"Goals completed: {', '.join(g.title for g in completed) or 'none'}",
        "Habits:",
        *(habit_lines or ["- none"]),
    ]
    return "\n".join(out)


async def update_settings(ctx: ToolContext, args: dict) -> str:
    s = ctx.settings
    changed = []
    if args.get("timezone"):
        if not is_valid_timezone(args["timezone"]):
            raise ToolError(f"Unknown time zone '{args['timezone']}'. Use an IANA name like Europe/Berlin or America/New_York.")
        s.timezone = args["timezone"]
        changed.append("timezone")
    for key in ("quiet_start", "quiet_end", "checkin_window_start", "checkin_window_end"):
        value = args.get(key)
        if value:
            try:
                hours, minutes = value.split(":")
                assert 0 <= int(hours) < 24 and 0 <= int(minutes) < 60
            except (ValueError, AssertionError):
                raise ToolError(f"{key} must be HH:MM.")
            setattr(s, key, f"{int(hours):02d}:{int(minutes):02d}")
            changed.append(key)
    for key, low, high in (("checkins_min", 0, 4), ("checkins_max", 0, 4), ("followups", 0, 5)):
        if args.get(key) is not None:
            setattr(s, key, max(low, min(high, int(args[key]))))
            changed.append(key)
    if s.checkins_min > s.checkins_max:
        s.checkins_max = s.checkins_min
    if args.get("voice_mode"):
        if args["voice_mode"] not in ("spoken", "always", "never"):
            raise ToolError("voice_mode must be spoken, always or never.")
        s.voice_mode = args["voice_mode"]
        changed.append("voice_mode")
    if args.get("crisis_contacts") is not None:
        s.crisis_contacts = args["crisis_contacts"]
        changed.append("crisis_contacts")
    if args.get("morning_brief"):
        value = args["morning_brief"].strip().lower()
        if value != "off":
            try:
                hours, minutes = value.split(":")
                assert 0 <= int(hours) < 24 and 0 <= int(minutes) < 60
            except (ValueError, AssertionError):
                raise ToolError("morning_brief must be HH:MM or 'off'.")
            value = f"{int(hours):02d}:{int(minutes):02d}"
        await dbmod.kv_set(ctx.db, BRIEF_KEY, value)
        changed.append("morning_brief")
    if args.get("weather_place"):
        try:
            label, lat, lon = await weather.geocode(args["weather_place"])
        except weather.WeatherError as exc:
            raise ToolError(f"Could not set the weather place: {exc}. Ask for a nearby town or city name.")
        await weather.set_place(ctx.db, label, lat, lon)
        changed.append(f"weather_place ({label})")
    if any(k in changed for k in ("timezone", "checkin_window_start", "checkin_window_end", "checkins_min", "checkins_max", "morning_brief")):
        ctx.notes["replan_checkins"] = True
    return "Updated: " + (", ".join(changed) if changed else "nothing")


async def orientation_progress(ctx: ToolContext, args: dict) -> str:
    s = ctx.settings
    done = list(s.orientation_done_steps or [])
    for step in args.get("completed_steps", []) or []:
        if step not in ORIENTATION_STEPS:
            raise ToolError(f"Unknown step '{step}'. Steps: {', '.join(ORIENTATION_STEPS)}")
        if step not in done:
            done.append(step)
    s.orientation_done_steps = done
    if s.orientation_state == "not_started":
        s.orientation_state = "in_progress"
    if args.get("finished"):
        s.orientation_state = "done"
        ctx.notes["replan_checkins"] = True
        return "Orientation finished. Regular coaching and check-ins start now."
    remaining = [x for x in ORIENTATION_STEPS if x not in done]
    return f"Done so far: {', '.join(done) or 'none'}. Remaining: {', '.join(remaining) or 'none (call again with finished=true)'}."


# ---------------------------------------------------------------- definitions

S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}
WHEN = {"type": "string", "description": "ISO 8601 local time in the user's time zone, e.g. 2026-12-11T15:00"}


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "name": name,
        "description": description,
        "input_schema": {"type": "object", "properties": properties, "required": required or []},
    }


TOOL_DEFINITIONS: list[dict] = [
    {"type": "memory_20250818", "name": "memory"},
    _tool("read_skill", "Load one ADHD coaching skill (technique) from the library by name, before using it with the user.", {"name": S}, ["name"]),
    _tool("search_memory", "Search older daily and weekly summaries, memory notes and goals. Use when the user refers to something not in the current context.", {"query": S}, ["query"]),
    _tool(
        "create_goal",
        "Create a goal. Make it concrete and checkable first. Use status 'later' for ideas that are not for now. At most 3 goals can be active.",
        {"title": S, "why": {"type": "string", "description": "Why it matters to the user, in their words"}, "done_looks_like": S, "status": {"type": "string", "enum": ["active", "later"]}},
        ["title"],
    ),
    _tool(
        "update_goal",
        "Change a goal: edit fields, add a note, or change status. Setting status 'completed' schedules check-backs.",
        {"goal_id": I, "title": S, "why": S, "done_looks_like": S, "status": {"type": "string", "enum": ["active", "later", "completed", "dropped"]}, "note": S},
        ["goal_id"],
    ),
    _tool("record_goal_checkback", "Record the answer to a check-back on a completed goal: does it still hold?", {"goal_id": I, "still_holding": B, "note": S}, ["goal_id", "still_holding"]),
    _tool("list_goals", "List goals, including completed and dropped ones.", {"status": {"type": "string", "enum": ["all", "active", "later", "completed", "dropped"]}}),
    _tool("add_step", "Add a small next step under a goal. Small enough to start today.", {"goal_id": I, "text": S}, ["goal_id", "text"]),
    _tool("update_step", "Mark a step done or dropped, or reword it.", {"step_id": I, "status": {"type": "string", "enum": ["open", "done", "dropped"]}, "text": S}, ["step_id"]),
    _tool(
        "add_task",
        "Put something on the user's task list, which they see in the app and check off themselves. Open tasks carry over to the next day on their own.",
        {
            "title": {"type": "string", "description": "2 to 5 words, starting with a verb, in the user's words: 'Call the dentist'"},
            "first_step": {"type": "string", "description": "The tiniest way to begin, under 8 words: 'Open the number, nothing else'. The app shows it with the task, so leave it out of your reply."},
            "not_before": {**WHEN, "description": "Only if it can't or shouldn't be done yet: the local day it should appear, e.g. 2026-12-11T00:00"},
            "start_with_this": {"type": "boolean", "description": "Put it at the top, as the one to start with"},
            "place_id": {"type": "integer", "description": "Only if simply being at this saved place completes it"},
        },
        ["title"],
    ),
    _tool(
        "update_task",
        "Change a task on the list: check it off, reopen or remove it, reword it, give it a smaller first step, move it to the top, or keep it off the list until a day. Checking it off also stops its nudges.",
        {"task_id": I, "status": {"type": "string", "enum": ["done", "open", "removed"]}, "title": S, "first_step": S, "start_with_this": B, "not_before": WHEN, "place_id": I},
        ["task_id"],
    ),
    _tool(
        "save_place",
        "Let the user's phone notice a place, after they agreed. kind 'visit': being there for 20 minutes is the achievement, such as the gym; it gets checked off by itself. kind 'shop': you get a turn when they arrive, to send what they need there. Also use it to set a place again at a new spot.",
        {"name": {"type": "string", "description": "Short, as it fits after 'I'm at': 'the gym', 'Lidl'"}, "kind": {"type": "string", "enum": ["visit", "shop"]}, "habit_id": {"type": "integer", "description": "The habit a visit counts for"}},
        ["name", "kind"],
    ),
    _tool("forget_place", "Stop noticing a place.", {"place_id": I}, ["place_id"]),
    _tool(
        "create_commitment",
        "Save an if-then commitment with a time ('At 14:00, after lunch, I open the doc and write the heading'). Sends a nudge at due_at and a check afterwards. It belongs to a task: pass task_id if it is already on the list, otherwise title (2 to 5 words) and first_step for a new one.",
        {"plan": S, "due_at": WHEN, "task_id": I, "title": S, "first_step": S, "goal_id": I, "habit_id": I, "nudge": B, "check_after_minutes": I},
        ["plan", "due_at"],
    ),
    _tool(
        "record_outcome",
        "Record what happened with a commitment. Name the obstacle if it was not done.",
        {"commitment_id": I, "outcome": {"type": "string", "enum": ["done", "partly", "not_done", "rescheduled"]}, "obstacle": S},
        ["commitment_id", "outcome"],
    ),
    _tool(
        "create_habit",
        "Start tracking a habit. Always agree on a cue (when/where/after what) and the smallest version.",
        {"name": S, "why": S, "times_per_week": I, "cue": S, "smallest_version": S},
        ["name", "times_per_week"],
    ),
    _tool("update_habit", "Edit a habit's details.", {"habit_id": I, "name": S, "why": S, "times_per_week": I, "cue": S, "smallest_version": S}, ["habit_id"]),
    _tool("log_habit", "Record that the user did a habit (also ends a lapse and reports the gap).", {"habit_id": I, "note": S, "when": WHEN}, ["habit_id"]),
    _tool(
        "set_habit_state",
        "Pause, retire or reactivate a habit. Only when the user has clearly decided it. Lapses are detected automatically.",
        {"habit_id": I, "state": {"type": "string", "enum": ["active", "paused", "retired"]}, "user_decided": B, "revisit_date": WHEN},
        ["habit_id", "state", "user_decided"],
    ),
    _tool("list_habits", "List habits with state, last done time and gap history.", {}),
    _tool(
        "set_reminder",
        "Set a reminder message for later. Also use it, without being asked, to check back on something the user started or announced that has a later step (laundry in the washer: ask if it is hung up). follow_up=true means a gentle follow-up about 3 hours later if the user does not answer; use false for anything that doesn't need an answer. Pass task_id when it is about a task on the list, so it stops once they check that off.",
        {"text": S, "task_id": I, "due_at": WHEN, "repeat": {"type": "string", "enum": ["none", "daily", "weekdays", "weekly"]}, "follow_up": B},
        ["text", "due_at"],
    ),
    _tool("list_reminders", "List upcoming reminders and check-ins.", {}),
    _tool("cancel_reminder", "Cancel a pending reminder.", {"reminder_id": I}, ["reminder_id"]),
    _tool("snooze_reminder", "Move a pending reminder later.", {"reminder_id": I, "minutes": I}, ["reminder_id", "minutes"]),
    _tool("get_calendar_events", "Read the user's Google Calendar between two times.", {"start": WHEN, "end": WHEN}, ["start", "end"]),
    _tool(
        "create_calendar_block",
        "Add an appointment or time block to the user's Google Calendar, once or repeating. Propose it in chat first; call only after the user says yes. "
        "For a repeating one, call this once: start and end are the first time it happens, on a day that fits the pattern. Examples: every other Tuesday: repeat=weekly, every=2. "
        "Monday and Thursday: repeat=weekly, days=[MO, TH]. The last Friday of the month: repeat=monthly, same_weekday=true, start on a last Friday.",
        {
            "title": S, "start": WHEN, "end": WHEN, "description": S, "user_confirmed": B,
            "repeat": {"type": "string", "enum": ["none", "daily", "weekdays", "weekly", "monthly", "yearly"]},
            "every": {"type": "integer", "description": "2 = every other day, week, month or year. Default 1."},
            "days": {"type": "array", "items": {"type": "string", "enum": gcal.WEEKDAYS}, "description": "Only with weekly, for more than one day a week."},
            "same_weekday": {"type": "boolean", "description": "Only with monthly: true repeats on the same weekday of the month as start (second Tuesday; a fifth one counts as the last), false on the same date."},
            "until": {"type": "string", "description": "Last day it can happen, YYYY-MM-DD. Leave out until and times when it has no end."},
            "times": {"type": "integer", "description": "How many times in total, instead of until."},
        },
        ["title", "start", "end", "user_confirmed"],
    ),
    _tool("get_weather", "Weather forecast for the user's saved place: today, or up to 3 days.", {"days": I}),
    _tool("get_calendar_connect_link", "Get a link the user opens to connect Google Calendar, or where they can do it in the app.", {}),
    _tool("get_progress_stats", "Follow-through numbers, check-in answers, completed goals and habit gap history for the last N days.", {"days": I}),
    _tool(
        "update_settings",
        "Change the user's settings when they ask: time zone (IANA name), quiet hours, check-in window and count, follow-ups, voice replies, crisis contacts, morning brief time, weather place.",
        {
            "timezone": S,
            "quiet_start": {"type": "string", "description": "HH:MM"},
            "quiet_end": {"type": "string", "description": "HH:MM"},
            "checkin_window_start": {"type": "string", "description": "HH:MM"},
            "checkin_window_end": {"type": "string", "description": "HH:MM"},
            "checkins_min": I,
            "checkins_max": I,
            "followups": I,
            "voice_mode": {"type": "string", "enum": ["spoken", "always", "never"]},
            "crisis_contacts": {"type": "string", "description": "Crisis lines and emergency number for the user's country"},
            "morning_brief": {"type": "string", "description": "Local time HH:MM for the daily morning brief, or 'off'"},
            "weather_place": {"type": "string", "description": "Town or city for the weather, e.g. 'Esch-sur-Alzette'. Only the place, never a street address."},
        },
    ),
    _tool(
        "orientation_progress",
        "During orientation: mark steps as covered, and finished=true when all are done.",
        {"completed_steps": {"type": "array", "items": {"type": "string", "enum": ORIENTATION_STEPS}}, "finished": B},
    ),
]

HANDLERS: dict[str, Handler] = {
    "memory": memory,
    "read_skill": read_skill,
    "search_memory": search_memory,
    "create_goal": create_goal,
    "update_goal": update_goal,
    "record_goal_checkback": record_goal_checkback,
    "list_goals": list_goals,
    "add_step": add_step,
    "update_step": update_step,
    "add_task": add_task,
    "update_task": update_task,
    "save_place": save_place,
    "forget_place": forget_place,
    "create_commitment": create_commitment,
    "record_outcome": record_outcome,
    "create_habit": create_habit,
    "update_habit": update_habit,
    "log_habit": log_habit,
    "set_habit_state": set_habit_state,
    "list_habits": list_habits,
    "set_reminder": set_reminder,
    "list_reminders": list_reminders,
    "cancel_reminder": cancel_reminder,
    "snooze_reminder": snooze_reminder,
    "get_calendar_events": get_calendar_events,
    "create_calendar_block": create_calendar_block,
    "get_weather": get_weather,
    "get_calendar_connect_link": get_calendar_connect_link,
    "get_progress_stats": get_progress_stats,
    "update_settings": update_settings,
    "orientation_progress": orientation_progress,
}

_LOWER = {name.lower(): name for name in HANDLERS}


async def run_tool(ctx: ToolContext, name: str, args: dict) -> tuple[str, bool]:
    """Returns (result text, is_error). Accepts names that differ only in letter case."""
    handler = HANDLERS.get(name) or HANDLERS.get(_LOWER.get(name.lower(), ""))
    if handler is None:
        return f"Unknown tool '{name}'. Available: {', '.join(HANDLERS)}", True
    # On Postgres a savepoint undoes a half-finished tool call. SQLite (tests) skips it.
    use_savepoint = ctx.db.bind.dialect.name == "postgresql"
    try:
        if use_savepoint:
            async with ctx.db.begin_nested():
                result = await handler(ctx, args or {})
        else:
            result = await handler(ctx, args or {})
            await ctx.db.flush()
        return result, False
    except ToolError as exc:
        return str(exc), True
    except (ValueError, TypeError, KeyError) as exc:
        return f"Bad input for {name}: {exc}", True


def describe_args(args: dict) -> str:
    return json.dumps(args, ensure_ascii=False)[:300]
