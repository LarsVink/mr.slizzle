"""Sending the coach's messages to the user: text, plus a voice message when wanted."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app import db as dbmod
from app import push, telegram_api, tenant, voice
from app.config import config
from app.models import AppDevice

log = logging.getLogger(__name__)

TELEGRAM = "telegram_nudges"  # "backup": only when no phone got the notification. Otherwise always.


def wants_voice(voice_mode: str, user_spoke: bool) -> bool:
    if not config.voice_enabled:
        return False
    return voice_mode == "always" or (voice_mode == "spoken" and user_spoke)


async def send_reply(chat_id: int, text: str, *, voice_mode: str, user_spoke: bool) -> None:
    await telegram_api.send_message(chat_id, text)
    if wants_voice(voice_mode, user_spoke):
        try:
            await telegram_api.send_chat_action(chat_id, "record_voice")
            audio = await voice.synthesize(text)
            await telegram_api.send_voice(chat_id, audio)
        except Exception:
            log.exception("voice reply failed; text was sent")


async def deliver_proactive(text: str, kind: str, options: list[str] | None = None) -> bool:
    """Used by the scheduler. Proactive messages are text unless voice replies are set to 'always'."""
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        chat_id, voice_mode = settings.chat_id, settings.voice_mode
        backup = await dbmod.kv_get(db, TELEGRAM) == "backup"
        has_phone = (await db.execute(select(AppDevice.id).limit(1))).first() is not None
    on_phone = await push.send(text, kind, options)
    if chat_id is None:
        return has_phone  # it's in the chat, also when the notification itself didn't get through
    if backup and on_phone:
        return True
    try:
        await send_reply(chat_id, text, voice_mode=voice_mode, user_spoke=False)
        return True
    except Exception:
        log.exception("could not deliver %s message", kind)
        return on_phone > 0


async def alert(text: str) -> None:
    """Tell the owner something about the app itself."""
    with tenant.as_user(tenant.OWNER_ID):
        async with dbmod.session() as db:
            settings = await dbmod.get_settings(db)
    if settings.chat_id:
        await telegram_api.send_message(settings.chat_id, text)
