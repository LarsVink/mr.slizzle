"""Handling incoming Telegram messages and commands."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app import db as dbmod
from app import gcal, limits, mobile_api, scheduler, telegram_api, tenant, voice
from app.coach import engine
from app.config import config
from app.delivery import send_reply
from app.models import (
    Place,
    Task,
    Account,
    CalendarAuth,
    Checkin,
    Commitment,
    Goal,
    GuestSpend,
    Habit,
    HabitLapse,
    HabitLog,
    MemoryNote,
    ProcessedUpdate,
    RecentMessage,
    Reminder,
    Settings,
    Step,
    Summary,
    UsageDaily,
)
from app.timeutil import local_now, utcnow

log = logging.getLogger(__name__)

HELP_TEXT = (
    "I'm your ADHD coach. Write or send a voice message any time: when you're stuck, want to plan, or just did something.\n\n"
    "I check in once or twice a day at random times, follow up if you don't answer, and never message during quiet hours.\n\n"
    "Commands:\n"
    "/orientation - redo the getting-to-know-you intake\n"
    "/calendar - connect Google Calendar\n"
    "/app - connect the phone app (/app off disconnects it)\n"
    "/voice spoken|always|never - when I answer with voice\n"
    "/pause and /resume - stop or restart check-ins and reminders\n"
    "/cost - AI cost so far this month\n"
    "/export - all your data as a file\n"
    "/forget - delete your data\n\n"
    "You can also just ask: \"what do you know about me?\", \"forget that I ...\", \"remind me at 3 to ...\"."
)

USER_DATA_TABLES = [Task, Place, Step, Commitment, HabitLog, HabitLapse, Reminder, Checkin, Goal, Habit, MemoryNote, Summary, RecentMessage]


async def handle_update(update: dict) -> None:
    message = update.get("message")
    if not message:
        return
    sender = (message.get("from") or {}).get("id")
    if sender != config.allowed_telegram_user_id:
        log.warning("ignored message from unknown user id %s", sender)
        return
    with tenant.as_user(tenant.OWNER_ID):  # the Telegram bot is the owner's
        await _handle_update(update, message)


async def _handle_update(update: dict, message: dict) -> None:
    async with dbmod.session() as db:
        db.add(ProcessedUpdate(update_id=update["update_id"]))
        try:
            await db.commit()
        except IntegrityError:
            return  # Telegram resent an update we already handled
    chat_id = message["chat"]["id"]
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        if settings.chat_id != chat_id:
            settings.chat_id = chat_id
            await db.commit()
    try:
        await _handle_message(chat_id, message)
    except Exception:
        log.exception("failed to handle message")
        try:
            await telegram_api.send_message(chat_id, "Something went wrong on my side. Give it a minute and try again.")
        except Exception:
            log.exception("could not send error message")


async def _handle_message(chat_id: int, message: dict) -> None:
    text = (message.get("text") or "").strip()
    spoken = False
    if text.startswith("/"):
        handled = await handle_command(chat_id, text)
        if handled:
            return
    if "voice" in message or "audio" in message:
        if not config.voice_enabled:
            await telegram_api.send_message(chat_id, "Voice isn't set up on the server yet (OPENAI_API_KEY is missing), so please type for now.")
            return
        file_id = (message.get("voice") or message.get("audio"))["file_id"]
        await telegram_api.send_chat_action(chat_id, "typing")
        audio = await telegram_api.download_file(file_id)
        text = await voice.transcribe(audio)
        spoken = True
        if not text:
            await telegram_api.send_message(chat_id, "I couldn't make out that voice message. Could you try again?")
            return
    if not text:
        if message.get("caption"):
            text = message["caption"].strip()
        else:
            await telegram_api.send_message(chat_id, "I can read text and voice messages. Other attachments I can't see yet.")
            return

    await telegram_api.send_chat_action(chat_id, "typing")
    await limits.touch()
    await limits.count_message()
    turn = await engine.run_turn(user_text=text, voice=spoken)
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        voice_mode = settings.voice_mode
    await send_reply(chat_id, turn.text, voice_mode=voice_mode, user_spoke=spoken)
    if turn.notes.get("replan_checkins"):
        await scheduler.replan_today()


async def handle_command(chat_id: int, text: str) -> bool:
    """Returns True when the command was fully handled here."""
    parts = text.split()
    command = parts[0].split("@")[0].lower()
    args = parts[1:]

    if command == "/start":
        async with dbmod.session() as db:
            settings = await dbmod.get_settings(db)
            first_time = settings.orientation_state == "not_started"
            if first_time:
                settings.orientation_state = "in_progress"
                await db.commit()
        await telegram_api.send_chat_action(chat_id, "typing")
        turn = await engine.run_turn(user_text="Hi! I just started the bot." if first_time else "Hi, I'm back.")
        await telegram_api.send_message(chat_id, turn.text)
        return True

    if command == "/help":
        await telegram_api.send_message(chat_id, HELP_TEXT)
        return True

    if command == "/orientation":
        async with dbmod.session() as db:
            settings = await dbmod.get_settings(db)
            settings.orientation_state = "in_progress"
            settings.orientation_done_steps = []
            await db.commit()
        await telegram_api.send_chat_action(chat_id, "typing")
        turn = await engine.run_turn(user_text="I'd like to redo the orientation, please.")
        await telegram_api.send_message(chat_id, turn.text)
        return True

    if command in ("/pause", "/resume"):
        async with dbmod.session() as db:
            settings = await dbmod.get_settings(db)
            settings.paused = command == "/pause"
            await db.commit()
        if command == "/pause":
            await telegram_api.send_message(chat_id, "Paused. No check-ins, follow-ups or reminders until you send /resume. You can still write to me any time.")
        else:
            await telegram_api.send_message(chat_id, "Back on. Check-ins and reminders will start again.")
            await scheduler.replan_today()
        return True

    if command == "/voice":
        mode = args[0].lower() if args else ""
        if mode not in ("spoken", "always", "never"):
            async with dbmod.session() as db:
                current = (await dbmod.get_settings(db)).voice_mode
            await telegram_api.send_message(chat_id, f"Voice replies are '{current}'. Use /voice spoken (only when you speak), /voice always, or /voice never.")
            return True
        async with dbmod.session() as db:
            settings = await dbmod.get_settings(db)
            settings.voice_mode = mode
            await db.commit()
        note = "" if config.voice_enabled else " (Voice is not set up on the server yet, so this will apply once it is.)"
        await telegram_api.send_message(chat_id, f"Voice replies set to '{mode}'.{note}")
        return True

    if command == "/calendar":
        try:
            async with dbmod.session() as db:
                url = await gcal.start_auth(db)
                await db.commit()
        except gcal.NotConfigured as exc:
            await telegram_api.send_message(chat_id, str(exc))
            return True
        await telegram_api.send_message(chat_id, f"Open this link to connect Google Calendar (it works once):\n{url}")
        return True

    if command == "/app":
        if args and args[0].lower() == "off":
            count = await mobile_api.disconnect_all()
            await telegram_api.send_message(chat_id, "The app is disconnected." if count else "No phone was connected.")
            return True
        code = await mobile_api.new_pairing_code()
        await telegram_api.send_message(chat_id, f"Type this code in the app:\n\n{code}\n\nIt works once. Don't share it: whoever has it can read this chat.")
        return True

    if command == "/cost":
        await telegram_api.send_message(chat_id, await cost_report())
        return True

    if command == "/export":
        data = await export_data()
        await telegram_api.send_document(chat_id, f"coach-export-{date.today().isoformat()}.json", data, "All your data. Keep it somewhere safe.")
        return True

    if command == "/forget":
        await telegram_api.send_message(chat_id, await forget(args))
        return True

    return False  # unknown command: let the coach answer it


async def cost_report() -> str:
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        today = local_now(settings.timezone).date()
        rows = list((await db.execute(select(UsageDaily).where(UsageDaily.day >= today.replace(day=1)))).scalars())
    totals = {"requests": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    usd = 0.0
    daily = []
    for row in rows:
        totals["requests"] += row.requests
        totals["input"] += row.input_tokens
        totals["output"] += row.output_tokens
        totals["cache_read"] += row.cache_read_tokens
        totals["cache_write"] += row.cache_write_tokens
        day_usd = config.cost_usd(input_tokens=row.input_tokens, output_tokens=row.output_tokens, cache_read=row.cache_read_tokens, cache_write=row.cache_write_tokens)
        usd += day_usd
        if row.requests:
            daily.append((row.day, f"{row.day:%d %b}: ${day_usd:.2f} for {row.requests} requests ({100 * day_usd / row.requests:.1f} cents each)"))
    async with dbmod.system_session() as db:
        guests = (await db.execute(select(func.count()).select_from(Account).where(Account.id != tenant.OWNER_ID))).scalar() or 0
        guest_usd = ((await db.execute(select(func.sum(GuestSpend.micro_usd)).where(GuestSpend.day >= today.replace(day=1)))).scalar() or 0) / 1_000_000
    others = f"Other people: {guests} account{'s' if guests != 1 else ''}, about ${guest_usd:.2f} this month on top of yours.\n" if guests or guest_usd else ""
    recent = "".join(line + "\n" for _, line in sorted(daily)[-7:])
    return (
        f"You, this month: {totals['requests']} AI requests, about ${usd:.2f} for Claude ({config.claude_model}).\n"
        f"Tokens: {totals['input']:,} in, {totals['output']:,} out, {totals['cache_read']:,} from cache, {totals['cache_write']:,} saved to cache.\n"
        f"{recent}{others}"
        "This is an estimate; the Claude Console shows the real bill. Voice and Railway are billed separately."
    )


def _row_to_dict(row) -> dict:
    out = {}
    for column in row.__table__.columns:
        value = getattr(row, column.name)
        if isinstance(value, (datetime, date)):
            value = value.isoformat()
        out[column.name] = value
    return out


async def export_data() -> bytes:
    payload: dict = {"exported_at": utcnow().isoformat() + "Z"}
    async with dbmod.session() as db:
        for model in [Settings, *USER_DATA_TABLES, UsageDaily]:
            rows = (await db.execute(select(model))).scalars().all()
            payload[model.__tablename__] = [_row_to_dict(r) for r in rows]
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


async def forget(args: list[str]) -> str:
    target = " ".join(args).lower()
    if target == "calendar":
        async with dbmod.session() as db:
            auth = await db.get(CalendarAuth, tenant.current())
            if auth:
                auth.encrypted_credentials = None
                auth.connected_at = None
            await db.commit()
        return "Google Calendar disconnected and its access deleted. You can also remove access at myaccount.google.com/permissions."
    if target == "everything yes":
        async with dbmod.session() as db:
            for model in USER_DATA_TABLES:
                await db.execute(delete(model))
            settings = await dbmod.get_settings(db)
            settings.orientation_state = "not_started"
            settings.orientation_done_steps = []
            settings.crisis_contacts = ""
            await db.commit()
        return "Done. Everything I knew about you, your goals, habits, reminders and history is deleted. Send /start to begin fresh."
    if target == "everything":
        return "This deletes all your goals, habits, notes, summaries and reminders, and can't be undone. To confirm, send: /forget everything yes"
    return (
        "What should I forget?\n"
        "- One thing: just tell me in chat, e.g. \"forget that I mentioned my sister\".\n"
        "- Calendar access: /forget calendar\n"
        "- Everything: /forget everything\n"
        "Tip: /export first if you want a copy."
    )
