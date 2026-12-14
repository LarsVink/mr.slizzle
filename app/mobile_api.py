"""The private API for the phone app.

People sign in with Google or email (app.accounts). The owner can also connect a phone with a
one-time code from Telegram (/app), and then shares memory, goals, reminders and chat with it.
Either way the phone gets its own long random key, which says whose data it may see. Only a hash of
that key is stored here.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update

from app import db as dbmod
from app import accounts, delivery, gcal, limits, places, scheduler, screentime, tasks, tenant
from app.coach import context, engine
from app.models import AppDevice, Commitment, Goal, Habit, HabitLapse, Place, RecentMessage, Reminder, Step, Task
from app.timeutil import fmt_local, local_dt, local_now, parse_hhmm, to_utc, utcnow

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

CODE_KEY = "app_pairing"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no look-alikes such as 0/O or 1/I/L
CODE_LENGTH = 8
CODE_TRIES = 5


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# ------------------------------------------------------------------ connecting a phone


async def new_pairing_code() -> str:
    """A one-time code for the app. It works until it is used, replaced, or guessed wrong too often."""
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    data = {"hash": _hash(code), "tries": 0}
    async with dbmod.session() as db:
        await dbmod.kv_set(db, CODE_KEY, json.dumps(data))
        await db.commit()
    return f"{code[:4]}-{code[4:]}"


async def disconnect_all() -> int:
    async with dbmod.session() as db:
        count = (await db.execute(select(func.count()).select_from(AppDevice))).scalar() or 0
        await db.execute(delete(AppDevice))
        await dbmod.kv_set(db, CODE_KEY, "")
        await db.commit()
    return count


class PairIn(BaseModel):
    code: str = Field(max_length=40)
    name: str = Field(default="Phone", max_length=80)
    platform: str = Field(default="", max_length=16)


_pair_lock = asyncio.Lock()


@router.post("/pair")
async def pair(body: PairIn):
    with tenant.as_user(tenant.OWNER_ID):  # only the owner's Telegram gives out codes
        return await _pair(body)


async def _pair(body: PairIn) -> dict:
    code = "".join(c for c in body.code.upper() if c.isalnum())
    async with _pair_lock, dbmod.session() as db:
        raw = await dbmod.kv_get(db, CODE_KEY)
        data = json.loads(raw) if raw else None
        if not data:
            raise HTTPException(403, "That code no longer works. Send /app to Mr. Slizzle in Telegram for a new one.")
        if not secrets.compare_digest(_hash(code), data["hash"]):
            data["tries"] += 1
            await dbmod.kv_set(db, CODE_KEY, json.dumps(data) if data["tries"] < CODE_TRIES else "")
            await db.commit()
            raise HTTPException(403, "That code doesn't match. Check it and try again.")
        token = secrets.token_urlsafe(32)
        db.add(AppDevice(token_hash=_hash(token), name=body.name or "Phone", platform=body.platform))
        await dbmod.kv_set(db, CODE_KEY, "")
        await db.commit()
    log.info("a phone was connected")
    return {"token": token}


class SignInIn(BaseModel):
    id_token: str = Field(max_length=8192)
    name: str = Field(default="Phone", max_length=80)
    platform: str = Field(default="", max_length=16)
    timezone: str = Field(default="", max_length=64)


async def _verified(id_token: str) -> dict:
    try:
        return await accounts.verify(id_token)
    except accounts.SignInError as exc:
        raise HTTPException(403, str(exc)) from None


@router.post("/session")
async def sign_in(body: SignInIn):
    """Sign in or sign up, and connect this phone."""
    claims = await _verified(body.id_token)
    try:
        user_id, new = await accounts.sign_in(claims, body.timezone)
    except accounts.SignInError as exc:
        raise HTTPException(403, str(exc)) from None
    token = secrets.token_urlsafe(32)
    with tenant.as_user(user_id):
        async with dbmod.session() as db:
            db.add(AppDevice(token_hash=_hash(token), name=body.name or "Phone", platform=body.platform))
            await db.commit()
    log.info("a phone was signed in")
    return {"token": token, "new": new}


async def current_device(authorization: str = Header(default="")) -> int:
    """The phone making this request. From here on, the request only sees that phone's user."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() == "bearer" and token:
        async with dbmod.system_session() as db:
            device = (await db.execute(select(AppDevice).where(AppDevice.token_hash == _hash(token)))).scalars().first()
            if device:
                if utcnow() - device.last_seen_at > timedelta(minutes=10):
                    device.last_seen_at = utcnow()
                    await db.commit()
                tenant.set_current(device.user_id)
                return device.id
    raise HTTPException(401, "This phone isn't connected.")


@router.delete("/device")
async def disconnect(device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        await db.execute(delete(AppDevice).where(AppDevice.id == device_id))
        await db.commit()
    return {"ok": True}


class PushIn(BaseModel):
    push_token: str = Field(max_length=4096)


@router.put("/push-token")
async def save_push_token(body: PushIn, device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        device = await db.get(AppDevice, device_id)
        first_time = device.push_token is None
        device.push_token = body.push_token or None
        await db.commit()
    if body.push_token:
        # A phone belongs to whoever signed in on it last.
        async with dbmod.system_session() as db:
            await db.execute(update(AppDevice).where(AppDevice.push_token == body.push_token, AppDevice.id != device_id).values(push_token=None))
            await db.commit()
        if first_time:
            await scheduler.start_user()
    return {"ok": True}


# ------------------------------------------------------------------ account


@router.get("/account")
async def account(device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        telegram = (await dbmod.get_settings(db)).chat_id is not None
    return {"login": await accounts.login_email(), "telegram": telegram}


class LoginIn(BaseModel):
    id_token: str = Field(max_length=8192)


@router.post("/account/login")
async def add_login(body: LoginIn, device_id: int = Depends(current_device)):
    """Add a login to an account that was connected with a code."""
    claims = await _verified(body.id_token)
    try:
        await accounts.add_login(claims)
    except accounts.SignInError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"login": await accounts.login_email()}


@router.delete("/account")
async def delete_account(device_id: int = Depends(current_device)):
    await accounts.delete_everything()
    return {"ok": True}


# ------------------------------------------------------------------ connections


async def _connections(db) -> dict:
    telegram = None
    if (await dbmod.get_settings(db)).chat_id is not None:
        telegram = "backup" if await dbmod.kv_get(db, delivery.TELEGRAM) == "backup" else "always"
    return {"calendar": await gcal.status(db), "telegram": telegram}


@router.get("/connections")
async def connections(device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        found = await _connections(db)
        await db.commit()  # a renewed calendar token
        return found


@router.post("/calendar/connect")
async def connect_calendar(device_id: int = Depends(current_device)):
    """Where to send them. Google sends them back to the app, which calls /calendar/finish."""
    async with dbmod.session() as db:
        try:
            url = await gcal.start_auth(db, gcal.APP)
        except gcal.NotConfigured:
            raise HTTPException(409, "Google Calendar isn't set up on my server yet.") from None
        await db.commit()
        return {"url": url}


class CalendarIn(BaseModel):
    state: str = Field(max_length=200)
    code: str = Field(max_length=2000)


@router.post("/calendar/finish")
async def finish_calendar(body: CalendarIn, device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        try:
            await gcal.finish_auth(db, body.state, body.code)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        except Exception as exc:
            log.warning("connecting a calendar failed: %s", type(exc).__name__)
            raise HTTPException(502, "Google didn't let me in. Try again.") from None
        context.clear_calendar_cache()
        return await _connections(db)


@router.delete("/calendar")
async def disconnect_calendar(device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        await gcal.disconnect(db)
        context.clear_calendar_cache()
        return await _connections(db)


class TelegramIn(BaseModel):
    nudges: Literal["always", "backup"]


@router.put("/telegram")
async def telegram_nudges(body: TelegramIn, device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        await dbmod.kv_set(db, delivery.TELEGRAM, body.nudges)
        await db.commit()
        return await _connections(db)


class ScreenTimeIn(BaseModel):
    on: bool


@router.put("/screen-time")
async def screen_time(body: ScreenTimeIn, device_id: int = Depends(current_device)):
    """The phone does the measuring. This is only so he knows whether it's on."""
    async with dbmod.session() as db:
        await dbmod.kv_set(db, screentime.STATE, "on" if body.on else "off")
        await db.commit()
    return {"ok": True}


class ScrollingIn(BaseModel):
    minutes: int = Field(ge=1, le=600)


@router.post("/screen-time/noticed")
async def scrolling(body: ScrollingIn, device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        nudge = await screentime.noticed(db, await dbmod.get_settings(db), body.minutes)
        await db.commit()
    return {"nudge": nudge}


# ------------------------------------------------------------------ chat


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    spoken: bool = False
    # Made up by the app for each message, so a repeated request isn't answered twice.
    client_id: str = Field(min_length=8, max_length=64)
    # A picture shared from another app: a JPEG in base64, made smaller by the phone.
    picture: str = Field(default="", max_length=4_000_000)


def _checked_picture(data: str) -> str | None:
    if not data:
        return None
    try:
        start = base64.b64decode(data, validate=True)[:3]
    except ValueError:
        start = b""
    if start != b"\xff\xd8\xff":
        raise HTTPException(422, "I can't read that picture.")
    return data


_turns: dict[str, asyncio.Task] = {}


async def _answer(text: str, spoken: bool, picture: str | None) -> dict:
    back = await limits.touch()
    refusal = await limits.count_message()
    if refusal:
        async with engine.turn_lock(tenant.current()), dbmod.session() as db:
            await engine.add_message(db, "user", text, voice=spoken)
            await engine.add_message(db, "assistant", refusal)
            await db.commit()
        return {"text": refusal, "replies": []}
    if back:
        await scheduler.start_user()
    turn = await engine.run_turn(user_text=text, voice=spoken, picture=picture)
    if turn.notes.get("replan_checkins"):
        await scheduler.replan_today()
    return {"text": turn.text, "replies": turn.replies}


@router.get("/messages")
async def messages(after: int = 0, device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        rows = list((await db.execute(
            select(RecentMessage).where(RecentMessage.id > after).order_by(RecentMessage.id.desc()).limit(100)
        )).scalars())
    return {"messages": [
        {"id": r.id, "role": r.role, "text": r.text, "proactive": r.kind == "proactive", "at": r.created_at.isoformat() + "Z", "replies": r.replies or []}
        for r in reversed(rows)
    ]}


@router.post("/messages")
async def send(body: MessageIn, device_id: int = Depends(current_device)):
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "The message is empty.")
    picture = _checked_picture(body.picture)
    key = f"{device_id}:{body.client_id}"
    task = _turns.get(key)
    if task is None:
        # Its own task: the answer is finished and saved even if the phone loses the connection.
        task = _turns[key] = asyncio.create_task(_answer(text, body.spoken, picture))
        for old in list(_turns)[:-50]:
            if _turns[old].done():
                del _turns[old]
    try:
        return await asyncio.shield(task)
    except Exception:
        log.exception("app message failed")
        _turns.pop(key, None)
        raise HTTPException(502, "Something went wrong on my side. Give it a minute and try again.")


# ------------------------------------------------------------------ what he keeps track of


def _days(delta: timedelta) -> int:
    return max(1, round(delta.total_seconds() / 86400))


def habit_detail(habit: Habit, lapses: list[HabitLapse]) -> str:
    """One line on how the habit is going: about coming back, never about streaks. Lapses are newest first."""
    if habit.state == "paused":
        return "Paused"
    if habit.state == "lapsed":
        return f"Ready when you are: {habit.smallest_version}" if habit.smallest_version else "Ready when you are"
    ended = [x for x in lapses if x.ended_at]
    if ended:
        days = _days(ended[0].ended_at - ended[0].started_at)
        text = f"Back after {days} day{'s' if days != 1 else ''}."
        if len(ended) > 1:
            text += f" Last time it took {_days(ended[1].ended_at - ended[1].started_at)}."
        return text
    return habit.cue or f"{habit.times_per_week} times a week"


async def _events(db, tz: str) -> list[dict]:
    today = local_now(tz).date()
    items = []
    try:
        for event in await gcal.list_events(db, tasks.day_start(today, tz), tasks.day_start(today + timedelta(days=1), tz)):
            begins, ends = gcal.event_bounds_utc(event)
            when = f"{fmt_local(begins, tz, with_date=False)} to {fmt_local(ends, tz, with_date=False)}" if begins and ends else "All day"
            items.append({"title": event.get("summary", "(no title)"), "detail": when})
    except gcal.NotConnected:
        pass
    except Exception:
        log.exception("calendar read for the app failed")
    return items


async def _task_list(db) -> list[dict]:
    """What is on today's list: open tasks first, then what was checked off today."""
    settings = await dbmod.get_settings(db)
    todo, done, _ = await tasks.lists(db, settings.timezone)
    return [{"id": t.id, "title": t.title, "detail": t.first_step, "done": False} for t in todo] + [
        {"id": t.id, "title": t.title, "detail": t.note, "done": True} for t in done]


@router.get("/today")
async def today(device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        return {"tasks": await _task_list(db), "events": await _events(db, settings.timezone), "paused": settings.paused}


@router.get("/tasks")
async def task_list(device_id: int = Depends(current_device)):
    """For the widget, which asks often: without the appointments, so without asking Google."""
    async with dbmod.session() as db:
        return {"tasks": await _task_list(db)}


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=1000)


@router.post("/tasks")
async def add_task(body: TaskIn, device_id: int = Depends(current_device)):
    title = tasks.clean(body.title)
    if not title:
        raise HTTPException(422, "There's nothing to add yet.")
    async with dbmod.session() as db:
        await tasks.add(db, title[0].upper() + title[1:])
        await db.commit()
        return {"tasks": await _task_list(db)}


class TaskChange(BaseModel):
    action: Literal["done", "undo", "first", "tomorrow", "remove", "rename", "smaller"]
    title: str = Field(default="", max_length=1000)


@router.post("/tasks/{task_id}")
async def change_task(task_id: int, body: TaskChange, device_id: int = Depends(current_device)):
    smaller = await _smaller_step(task_id) if body.action == "smaller" else ""
    async with dbmod.session() as db:
        task = await db.get(Task, task_id)
        if task is None:
            raise HTTPException(404, "That one isn't on the list any more.")
        settings = await dbmod.get_settings(db)
        if body.action == "done":
            await tasks.complete(db, task)
        elif body.action == "undo":
            await tasks.reopen(db, task)
        elif body.action == "first":
            await tasks.start_with(db, task)
        elif body.action == "tomorrow":
            await tasks.tomorrow(db, task, settings.timezone)
        elif body.action == "remove":
            await tasks.remove(db, task)
        elif body.action == "smaller":
            task.first_step = smaller
        elif title := tasks.clean(body.title):
            task.title = title
        await db.commit()
        return {"tasks": await _task_list(db)}


async def _smaller_step(task_id: int) -> str:
    """Ask the coach for a (smaller) first step. No database connection is held while he thinks."""
    async with dbmod.session() as db:
        task = await db.get(Task, task_id)
        if task is None:
            raise HTTPException(404, "That one isn't on the list any more.")
        title, step = task.title, task.first_step
    refusal = await limits.count_message()
    if refusal:
        raise HTTPException(429, refusal)
    try:
        answer = await engine.simple_completion(
            prompt=f"Task: {title}\n" + (f"The current first step is still too big: {step}" if step else "It has no first step yet."),
            system_text=(
                "You help someone with ADHD begin a task. Reply with only the first physical action, under 8 words, plain text, in the language of the task. "
                "It takes less than two minutes, is almost silly to refuse, and needs no decisions. If a current step is given, make yours clearly smaller. "
                "Examples: 'Open the number, nothing else'. 'One sock counts'. 'Put the letter on the table'."
            ),
            max_tokens=2000,
        )
    except Exception:
        log.exception("could not make a task smaller")
        answer = ""
    lines = [line.strip().strip("\"'") for line in answer.splitlines() if line.strip()]
    if not lines:
        raise HTTPException(502, "I couldn't think of one just now. Try again in a moment.")
    return tasks.clean(lines[0])[:100]


# ------------------------------------------------------------------ places


async def _place_list(db) -> list[dict]:
    rows = (await db.execute(select(Place).order_by(Place.id))).scalars()
    return [{"id": p.id, "name": p.name, "kind": p.kind, "asked": p.asked_at.isoformat(), "ready": p.ready} for p in rows]


@router.get("/places")
async def list_places(device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        if not await dbmod.kv_get(db, places.SUPPORTED):
            await dbmod.kv_set(db, places.SUPPORTED, "yes")
            await db.commit()
        return {"places": await _place_list(db)}


async def _own_place(db, place_id: int) -> Place:
    place = await db.get(Place, place_id)
    if place is None:
        raise HTTPException(404, "I don't know that place any more.")
    return place


@router.put("/places/{place_id}")
async def place_ready(place_id: int, device_id: int = Depends(current_device)):
    """The phone has saved where this is. It doesn't tell us."""
    async with dbmod.session() as db:
        (await _own_place(db, place_id)).ready = True
        await db.commit()
        return {"places": await _place_list(db)}


@router.delete("/places/{place_id}")
async def forget_place(place_id: int, device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        await places.forget(db, await _own_place(db, place_id))
        await db.commit()
        return {"places": await _place_list(db)}


class PlaceEvent(BaseModel):
    event: Literal["arrived", "left"]
    at: datetime  # when it happened; the phone may only get through later


@router.post("/places/{place_id}/event")
async def place_event(place_id: int, body: PlaceEvent, device_id: int = Depends(current_device)):
    at = body.at.astimezone(timezone.utc).replace(tzinfo=None) if body.at.tzinfo else body.at
    at = min(at, utcnow())
    if utcnow() - at > timedelta(days=2):
        return {"ok": True}
    async with dbmod.session() as db:
        place = await _own_place(db, place_id)
        settings = await dbmod.get_settings(db)
        await (places.arrived if body.event == "arrived" else places.left)(db, settings, place, at)
        await db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ goals and habits


@router.get("/tracking")
async def tracking(device_id: int = Depends(current_device)):
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        tz = settings.timezone
        today = local_now(tz).date()
        start = to_utc(local_dt(today, parse_hhmm("00:00"), tz), tz)
        end = to_utc(local_dt(today + timedelta(days=1), parse_hhmm("00:00"), tz), tz)
        # "today" is only for app versions before 0.3, which have no task list.
        items = [{"kind": "event", **event} for event in await _events(db, tz)]
        open_today = (await db.execute(
            select(Commitment).where(Commitment.outcome.is_(None), Commitment.due_at < end).order_by(Commitment.due_at.desc()).limit(8)
        )).scalars()
        # No times here: he picks them himself, and people would rather not see when a nudge is coming.
        items += [{"kind": "task", "title": c.plan, "detail": "Today" if c.due_at >= start else "Still open"} for c in open_today]
        waiting = (await db.execute(
            select(func.count()).select_from(Reminder).where(Reminder.kind == "reminder", Reminder.status == "pending", Reminder.due_at >= start, Reminder.due_at < end)
        )).scalar() or 0
        if waiting:
            items.append({"kind": "reminder", "title": f"{waiting} reminder{'s' if waiting != 1 else ''}", "detail": "I'll bring it up later" if waiting == 1 else "I'll bring them up later"})

        goals = []
        for goal in (await db.execute(select(Goal).where(Goal.status == "active").order_by(Goal.created_at))).scalars():
            step = (await db.execute(select(Step).where(Step.goal_id == goal.id, Step.status == "open").order_by(Step.created_at).limit(1))).scalars().first()
            goals.append({"title": goal.title, "detail": f"Next: {step.text}" if step else "No next step yet"})

        habits = []
        for habit in (await db.execute(select(Habit).where(Habit.state != "retired").order_by(Habit.id))).scalars():
            lapses = list((await db.execute(select(HabitLapse).where(HabitLapse.habit_id == habit.id).order_by(HabitLapse.started_at.desc()).limit(3))).scalars())
            habits.append({"title": habit.name, "detail": habit_detail(habit, lapses), "state": habit.state})
    return {"today": items, "goals": goals, "habits": habits, "paused": settings.paused}
