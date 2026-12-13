"""Notifications to the phone app, sent through Firebase Cloud Messaging.

Off until FIREBASE_SERVICE_ACCOUNT (the service account key, as JSON) is set. Until then, and
alongside it, Telegram delivers everything.
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
from sqlalchemy import select, update

from app import db as dbmod
from app import replies
from app.config import config
from app.models import AppDevice

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"

_credentials = None


def enabled() -> bool:
    return bool(config.firebase_service_account)


async def _access() -> tuple[str, str]:
    """(project id, access token)"""
    global _credentials
    if _credentials is None:
        from google.oauth2 import service_account

        _credentials = service_account.Credentials.from_service_account_info(json.loads(config.firebase_service_account), scopes=[SCOPE])
    if not _credentials.valid:
        from google.auth.transport.requests import Request

        await asyncio.to_thread(_credentials.refresh, Request())
    return _credentials.project_id, _credentials.token


def build_message(token: str, text: str, kind: str, options: list[str] | None = None) -> dict:
    data = {"title": "Mr. Slizzle", "message": text[:1000], "channelId": "nudges", "body": json.dumps({"kind": kind})}
    if category := replies.category(options):
        data["categoryId"] = category  # which answer buttons to show
    return {"message": {"token": token, "data": data, "android": {"priority": "HIGH", "ttl": "14400s"}}}


RETRIES = (1, 4)  # seconds to wait when Firebase is briefly unavailable


async def _post(client, url: str, access: str, message: dict):
    for delay in (*RETRIES, None):
        try:
            response = await client.post(url, headers={"Authorization": f"Bearer {access}"}, json=message)
            if response.status_code < 500 or delay is None:
                return response
        except httpx.TransportError:
            if delay is None:
                raise
        await asyncio.sleep(delay)


async def send(text: str, kind: str, options: list[str] | None = None) -> int:
    """Send to each of the current user's phones. Returns how many got it. Never raises."""
    if not enabled():
        return 0
    sent = 0
    try:
        async with dbmod.session() as db:
            devices = [(d.id, d.push_token) for d in (await db.execute(select(AppDevice).where(AppDevice.push_token.is_not(None)))).scalars()]
        if not devices:
            return 0
        project, access = await _access()
        async with httpx.AsyncClient(timeout=20) as client:
            for device_id, token in devices:
                response = await _post(client, f"https://fcm.googleapis.com/v1/projects/{project}/messages:send", access, build_message(token, text, kind, options))
                if response.status_code == 200:
                    sent += 1
                    continue
                if response.status_code == 404:  # the app was removed or reinstalled
                    async with dbmod.session() as db:
                        await db.execute(update(AppDevice).where(AppDevice.id == device_id).values(push_token=None))
                        await db.commit()
                log.warning("phone notification failed: HTTP %s", response.status_code)
    except Exception as exc:
        log.warning("phone notification failed: %s", type(exc).__name__)
    return sent
