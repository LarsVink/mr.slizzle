"""Google Calendar: OAuth connect flow, reading events, adding time blocks.

The Google client library is synchronous, so calls run in a worker thread.
Credentials are stored encrypted (Fernet, key in TOKEN_ENCRYPTION_KEY).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app import tenant
from app.config import config
from app.models import CalendarAuth
from app.timeutil import fmt_local, to_local, utcnow

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.events", "https://www.googleapis.com/auth/calendar.readonly"]
CALLBACK_PATH = "/google/callback"


class NotConnected(Exception):
    pass


class NotConfigured(Exception):
    pass


def available() -> bool:
    """Whether the current user can connect a calendar."""
    return config.calendar_enabled and tenant.current() == tenant.OWNER_ID


def _fernet() -> Fernet:
    if not config.token_encryption_key:
        raise NotConfigured("TOKEN_ENCRYPTION_KEY is not set.")
    return Fernet(config.token_encryption_key.encode())


def _client_config() -> dict:
    return {
        "web": {
            "client_id": config.google_client_id,
            "client_secret": config.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [f"{config.public_base_url}{CALLBACK_PATH}"],
        }
    }


def _flow(state: str | None = None):
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(_client_config(), scopes=SCOPES, state=state)
    flow.redirect_uri = f"{config.public_base_url}{CALLBACK_PATH}"
    return flow


async def start_auth(db: AsyncSession) -> str:
    """Create a one-time connect URL (owner only: Google has to approve the app before others can use it). The user opens it, signs in with Google, and is sent back to /google/callback."""
    if not config.calendar_enabled:
        raise NotConfigured("Google Calendar is not set up on the server yet (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, TOKEN_ENCRYPTION_KEY and a public URL are needed).")
    if not available():
        raise NotConfigured("Connecting a calendar isn't possible for this user yet.")
    state = secrets.token_urlsafe(24)
    flow = _flow(state)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    auth = await db.get(CalendarAuth, tenant.current()) or CalendarAuth()
    auth.oauth_state = state
    auth.code_verifier = getattr(flow, "code_verifier", None)
    db.add(auth)
    await db.flush()
    return url


async def finish_auth(db: AsyncSession, state: str, code: str) -> None:
    auth = await db.get(CalendarAuth, tenant.current())
    if auth is None or not auth.oauth_state or not secrets.compare_digest(auth.oauth_state, state or ""):
        raise ValueError("This link has expired. Ask the coach for a new one.")
    flow = _flow(state)
    if auth.code_verifier:
        flow.code_verifier = auth.code_verifier
    await asyncio.to_thread(flow.fetch_token, code=code)
    creds = flow.credentials
    auth.encrypted_credentials = _fernet().encrypt(creds.to_json().encode()).decode()
    auth.oauth_state = None
    auth.code_verifier = None
    auth.connected_at = utcnow()
    await db.commit()


async def _credentials(db: AsyncSession):
    from google.oauth2.credentials import Credentials

    if not config.calendar_enabled:
        raise NotConnected()
    auth = await db.get(CalendarAuth, tenant.current())
    if auth is None or not auth.encrypted_credentials:
        raise NotConnected()
    try:
        info = json.loads(_fernet().decrypt(auth.encrypted_credentials.encode()))
    except InvalidToken as exc:
        log.error("calendar credentials could not be decrypted (TOKEN_ENCRYPTION_KEY changed?)")
        raise NotConnected() from exc
    creds = Credentials.from_authorized_user_info(info, SCOPES)
    if not creds.valid and creds.refresh_token:
        from google.auth.transport.requests import Request

        await asyncio.to_thread(creds.refresh, Request())
        auth.encrypted_credentials = _fernet().encrypt(creds.to_json().encode()).decode()
        await db.flush()
    return creds


def _service(creds):
    from googleapiclient.discovery import build

    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _rfc3339(dt_utc: datetime) -> str:
    return dt_utc.replace(tzinfo=timezone.utc).isoformat()


async def list_events(db: AsyncSession, start_utc: datetime, end_utc: datetime) -> list[dict]:
    creds = await _credentials(db)

    def call():
        service = _service(creds)
        result = service.events().list(
            calendarId="primary",
            timeMin=_rfc3339(start_utc),
            timeMax=_rfc3339(end_utc),
            singleEvents=True,
            orderBy="startTime",
            maxResults=50,
        ).execute()
        return result.get("items", [])

    return await asyncio.to_thread(call)


async def create_event(db: AsyncSession, title: str, start_utc: datetime, end_utc: datetime, tz: str, description: str = "") -> str:
    creds = await _credentials(db)
    body = {
        "summary": title,
        "description": (description + "\n\nAdded by your ADHD coach.").strip(),
        "start": {"dateTime": to_local(start_utc, tz).isoformat(), "timeZone": tz},
        "end": {"dateTime": to_local(end_utc, tz).isoformat(), "timeZone": tz},
        "reminders": {"useDefault": True},
    }

    def call():
        return _service(creds).events().insert(calendarId="primary", body=body).execute()

    event = await asyncio.to_thread(call)
    return event.get("htmlLink", "")


def _parse_time(value: dict) -> tuple[datetime | None, bool]:
    if "dateTime" in value:
        dt = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).replace(tzinfo=None), False
    if "date" in value:
        return datetime.fromisoformat(value["date"]), True
    return None, False


def event_bounds_utc(event: dict) -> tuple[datetime | None, datetime | None]:
    start, all_day = _parse_time(event.get("start", {}))
    end, _ = _parse_time(event.get("end", {}))
    if all_day:
        return None, None  # all-day events do not block check-ins
    return start, end


def format_event(event: dict, tz: str) -> str:
    start, all_day = _parse_time(event.get("start", {}))
    end, _ = _parse_time(event.get("end", {}))
    title = event.get("summary", "(no title)")
    if all_day and start:
        return f"- {start.strftime('%a %Y-%m-%d')} all day: {title}"
    return f"- {fmt_local(start, tz)} to {fmt_local(end, tz, with_date=False)}: {title}"
