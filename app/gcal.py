"""Google Calendar: OAuth connect flow, reading events, adding time blocks.

The Google client library is synchronous, so calls run in a worker thread.
Credentials are stored encrypted (Fernet, key in TOKEN_ENCRYPTION_KEY).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from datetime import date, datetime, time, timezone

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as dbmod
from app import tenant
from app.config import config
from app.models import CalendarAuth
from app.timeutil import fmt_local, local_dt, to_local, to_utc, utcnow

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]  # reading and adding events, nothing else
CALLBACK_PATH = "/google/callback"
APP_RETURN = "mrslizzle-calendar://done"
# What Google sends back starts with how it was asked for. "app.": the phone that asked has to finish it, so a
# connect link sent to someone else can't hand over their calendar. "link.": a link from the owner's own chat.
APP, LINK = "app.", "link."

# People can have granted more or less than asked. finish_auth checks what matters.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class NotConnected(Exception):
    pass


class Expired(NotConnected):
    """It was connected, but Google doesn't accept it any more."""


class NotConfigured(Exception):
    pass


def available() -> bool:
    return config.calendar_enabled


def offered() -> bool:
    """Whether he may bring it up himself. Until Google approves the app, it would be a dead end for most people."""
    return available() and (tenant.current() == tenant.OWNER_ID or config.calendar_approved)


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


async def start_auth(db: AsyncSession, via: str) -> str:
    """Create a one-time connect URL for the current user. They sign in with Google and are sent back to /google/callback."""
    if not config.calendar_enabled:
        raise NotConfigured("Google Calendar is not set up on the server yet (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, TOKEN_ENCRYPTION_KEY and a public URL are needed).")
    if via == LINK and tenant.current() != tenant.OWNER_ID:
        raise NotConfigured("There is no link for them. They connect it in the app: Settings, Connections, Google Calendar.")
    state = via + secrets.token_urlsafe(24)
    flow = _flow(state)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    auth = await db.get(CalendarAuth, tenant.current()) or CalendarAuth()
    auth.oauth_state = state
    auth.code_verifier = getattr(flow, "code_verifier", None)
    db.add(auth)
    await db.flush()
    return url


async def finish_auth(db: AsyncSession, state: str, code: str) -> None:
    auth = await db.get(CalendarAuth, tenant.current())
    if auth is None or not auth.oauth_state or not secrets.compare_digest(auth.oauth_state, state or ""):
        raise ValueError("That took too long or was already used. Start again.")
    flow = _flow(state)
    if auth.code_verifier:
        flow.code_verifier = auth.code_verifier
    await asyncio.to_thread(flow.fetch_token, code=code)
    creds = flow.credentials
    granted = flow.oauth2session.token.get("scope") or SCOPES
    if SCOPES[0] not in (granted.split() if isinstance(granted, str) else granted):
        raise ValueError("Google didn't give access to your calendar. Try again and leave the calendar box ticked.")
    if not creds.refresh_token:
        raise ValueError("Google only gave short access. Try again.")
    auth.encrypted_credentials = _fernet().encrypt(creds.to_json().encode()).decode()
    auth.oauth_state = None
    auth.code_verifier = None
    auth.connected_at = utcnow()
    await db.commit()


async def status(db: AsyncSession) -> str:
    """"none" (not set up on this server), "off", "on" or "again" (has to be connected again)."""
    if not available():
        return "none"
    try:
        await _credentials(db)
    except Expired:
        return "again"
    except NotConnected:
        return "off"
    except Exception as exc:  # Google can't be reached right now
        log.warning("calendar check failed: %s", type(exc).__name__)
    return "on"


async def disconnect(db: AsyncSession) -> None:
    """Delete the access here and give it back to Google."""
    auth = await db.get(CalendarAuth, tenant.current())
    if auth is None:
        return
    encrypted = auth.encrypted_credentials
    auth.encrypted_credentials = auth.connected_at = auth.oauth_state = auth.code_verifier = None
    await db.commit()
    if not encrypted:
        return
    try:
        info = json.loads(_fernet().decrypt(encrypted.encode()))
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post("https://oauth2.googleapis.com/revoke", data={"token": info.get("refresh_token") or info.get("token")})
        if response.status_code != 200:
            log.warning("calendar access could not be given back: HTTP %s", response.status_code)
    except Exception as exc:
        log.warning("calendar access could not be given back: %s", type(exc).__name__)


async def _credentials(db: AsyncSession):
    from google.oauth2.credentials import Credentials

    if not config.calendar_enabled:
        raise NotConnected()
    auth = await db.get(CalendarAuth, tenant.current())
    if auth is None or not auth.encrypted_credentials:
        raise Expired() if auth and auth.connected_at else NotConnected()
    try:
        info = json.loads(_fernet().decrypt(auth.encrypted_credentials.encode()))
    except InvalidToken as exc:
        log.error("calendar credentials could not be decrypted (TOKEN_ENCRYPTION_KEY changed?)")
        raise Expired() from exc
    creds = Credentials.from_authorized_user_info(info, SCOPES)
    if not creds.valid and creds.refresh_token:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request

        try:
            await asyncio.to_thread(creds.refresh, Request())
        except RefreshError as exc:
            if "invalid_grant" not in str(exc):
                raise
            # Taken back in the Google account, or ended by Google (after a week while the app is in testing).
            log.warning("calendar access has ended")
            async with dbmod.session() as own:  # saved also when the caller doesn't commit
                (await own.get(CalendarAuth, tenant.current())).encrypted_credentials = None
                await own.commit()
            raise Expired() from exc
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


WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
DAY_WORDS = dict(zip(WEEKDAYS, ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]))
UNITS = {"daily": "day", "weekdays": "week", "weekly": "week", "monthly": "month", "yearly": "year"}
MAX_TIMES = 730


def repeat_rule(
    start_utc: datetime, tz: str, repeat: str, every: int = 1, days: list[str] | None = None,
    same_weekday: bool = False, until: date | None = None, times: int | None = None,
) -> tuple[str, str]:
    """The rule Google wants for a repeating event (RFC 5545), and the same in words. ValueError says what doesn't fit.

    Google always counts the start itself as the first one, so it has to fall on a day of the rule.
    """
    if repeat not in UNITS:
        raise ValueError(f"repeat must be one of {', '.join(UNITS)}")
    if not 1 <= every <= 99:
        raise ValueError("every must be 1 to 99")
    if until and times:
        raise ValueError("give either until or times, not both")
    if days and repeat != "weekly":
        raise ValueError("days only goes with repeat=weekly")
    if same_weekday and repeat != "monthly":
        raise ValueError("same_weekday only goes with repeat=monthly")
    start = to_local(start_utc, tz)
    today = WEEKDAYS[start.weekday()]
    parts = [f"FREQ={'WEEKLY' if repeat == 'weekdays' else repeat.upper()}"]
    if every > 1:
        parts.append(f"INTERVAL={every}")
    words = f"every {every} {UNITS[repeat]}s" if every > 1 else f"every {UNITS[repeat]}"

    if repeat in ("weekly", "weekdays"):
        wanted = WEEKDAYS[:5] if repeat == "weekdays" else [d for d in WEEKDAYS if d in (days or [today])]
        if days and len(wanted) != len(set(days)):
            raise ValueError(f"days must be from {', '.join(WEEKDAYS)}")
        if today not in wanted:
            raise ValueError(f"start is a {DAY_WORDS[today]}, which isn't one of the days. Set start (and end) to the first day it should happen")
        parts.append("BYDAY=" + ",".join(wanted))
        words += " on " + ("weekdays" if repeat == "weekdays" else " and ".join(DAY_WORDS[d] for d in wanted))
    elif repeat == "monthly" and same_weekday:
        nth = (start.day - 1) // 7 + 1
        parts.append(f"BYDAY={-1 if nth == 5 else nth}{today}")  # not every month has a fifth one: then the last
        words += f" on the {['first', 'second', 'third', 'fourth', 'last'][nth - 1]} {DAY_WORDS[today]}"
    elif repeat == "monthly" and start.day > 28:
        # On its own, the 31st would skip every shorter month. This takes the last day there.
        parts.append(f"BYMONTHDAY={','.join(str(d) for d in range(28, start.day + 1))};BYSETPOS=-1")
        words += f" on day {start.day}, or the last day of a shorter month"
    elif repeat == "monthly":
        parts.append(f"BYMONTHDAY={start.day}")
        words += f" on day {start.day}"

    if until:
        if until < start.date():
            raise ValueError("until is before the first one")
        parts.append(f"UNTIL={to_utc(local_dt(until, time(23, 59, 59), tz), tz):%Y%m%dT%H%M%SZ}")
        words += f", until {until:%a %Y-%m-%d}"
    elif times is not None:
        if not 2 <= times <= MAX_TIMES:
            raise ValueError(f"times must be 2 to {MAX_TIMES}")
        parts.append(f"COUNT={times}")
        words += f", {times} times"
    else:
        words += ", with no end date"
    return "RRULE:" + ";".join(parts), words


async def create_event(db: AsyncSession, title: str, start_utc: datetime, end_utc: datetime, tz: str, description: str = "", rule: str = "") -> str:
    creds = await _credentials(db)
    body = {
        "summary": title,
        "description": (description + "\n\nAdded by your ADHD coach.").strip(),
        "start": {"dateTime": to_local(start_utc, tz).isoformat(), "timeZone": tz},
        "end": {"dateTime": to_local(end_utc, tz).isoformat(), "timeZone": tz},
        "reminders": {"useDefault": True},
    }
    if rule:
        body["recurrence"] = [rule]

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
    title = event.get("summary", "(no title)") + (" (repeats)" if event.get("recurringEventId") else "")
    if all_day and start:
        return f"- {start.strftime('%a %Y-%m-%d')} all day: {title}"
    return f"- {fmt_local(start, tz)} to {fmt_local(end, tz, with_date=False)}: {title}"
