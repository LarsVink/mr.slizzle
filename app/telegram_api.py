"""A thin client for the Telegram Bot API (https://core.telegram.org/bots/api)."""

from __future__ import annotations

import asyncio
import logging

import httpx

from app.config import config

log = logging.getLogger(__name__)

MAX_TEXT = 4000  # Telegram's limit is 4096 characters per message


def _url(method: str) -> str:
    return f"https://api.telegram.org/bot{config.telegram_bot_token}/{method}"


RETRY_DELAYS = (1, 3, 8)  # seconds between attempts when Telegram can't be reached


async def call(method: str, **params) -> dict:
    # Retry only when the connection never got through, so a message is never sent twice.
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                response = await client.post(_url(method), json=params)
            break
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            if attempt == len(RETRY_DELAYS):
                # Raise without the request URL, which contains the bot token.
                raise RuntimeError(f"Telegram {method} failed: could not connect") from None
            log.warning("Telegram %s: could not connect (%s), retrying", method, type(exc).__name__)
            await asyncio.sleep(RETRY_DELAYS[attempt])
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {data.get('description')}")
    return data["result"]


def split_text(text: str) -> list[str]:
    chunks, current = [], ""
    for paragraph in text.split("\n"):
        if len(current) + len(paragraph) + 1 > MAX_TEXT:
            if current:
                chunks.append(current)
            while len(paragraph) > MAX_TEXT:
                chunks.append(paragraph[:MAX_TEXT])
                paragraph = paragraph[MAX_TEXT:]
            current = paragraph
        else:
            current = f"{current}\n{paragraph}" if current else paragraph
    if current:
        chunks.append(current)
    return chunks or [""]


async def send_message(chat_id: int, text: str) -> None:
    for chunk in split_text(text):
        await call("sendMessage", chat_id=chat_id, text=chunk, link_preview_options={"is_disabled": True})


async def send_chat_action(chat_id: int, action: str = "typing") -> None:
    try:
        await call("sendChatAction", chat_id=chat_id, action=action)
    except Exception:
        pass


async def send_voice(chat_id: int, ogg_bytes: bytes) -> None:
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(_url("sendVoice"), data={"chat_id": str(chat_id)}, files={"voice": ("reply.ogg", ogg_bytes, "audio/ogg")})
        data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram sendVoice failed: {data.get('description')}")


async def send_document(chat_id: int, filename: str, content: bytes, caption: str = "") -> None:
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(_url("sendDocument"), data={"chat_id": str(chat_id), "caption": caption}, files={"document": (filename, content, "application/json")})
        data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram sendDocument failed: {data.get('description')}")


async def download_file(file_id: str) -> bytes:
    info = await call("getFile", file_id=file_id)
    path = info["file_path"]
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.get(f"https://api.telegram.org/file/bot{config.telegram_bot_token}/{path}")
    if response.status_code != 200:
        # never raise_for_status here: its message would contain the URL, and the URL contains the token
        raise RuntimeError(f"Telegram file download failed with status {response.status_code}")
    return response.content


async def set_webhook(url: str, secret: str) -> None:
    await call("setWebhook", url=url, secret_token=secret, allowed_updates=["message"], drop_pending_updates=False)


async def set_commands() -> None:
    commands = [
        {"command": "help", "description": "What I can do"},
        {"command": "orientation", "description": "Redo the getting-to-know-you intake"},
        {"command": "calendar", "description": "Connect Google Calendar"},
        {"command": "voice", "description": "Voice replies: spoken, always or never"},
        {"command": "pause", "description": "Pause all check-ins and reminders"},
        {"command": "resume", "description": "Turn check-ins and reminders back on"},
        {"command": "app", "description": "Connect the phone app"},
        {"command": "cost", "description": "AI cost so far this month"},
        {"command": "export", "description": "Get all your data as a file"},
        {"command": "forget", "description": "Delete your data"},
    ]
    try:
        await call("setMyCommands", commands=commands)
    except Exception:
        log.exception("setMyCommands failed")
