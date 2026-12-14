"""Accounts: signing in with Google, through Firebase, and deleting everything again.

The app signs the person in with Firebase and sends us the resulting ID token. We check that token
once and give the phone its own key (app.mobile_api). Accounts are matched on Firebase's user id,
never on the email address.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app import db as dbmod
from app import gcal, tenant
from app.coach import engine
from app.config import config
from app.models import Account, Base, CalendarAuth, Owned, Settings
from app.timeutil import is_valid_timezone

log = logging.getLogger(__name__)

WELCOME = (
    "Hi, I'm Mr. Slizzle. I'm an AI coach for people with ADHD, so not a therapist or a doctor, and I have no legs. "
    "I remember things, break them into small pieces and nudge you at decent moments.\n\n"
    "First I'd like to get to know you a little. It takes about ten minutes and you can stop whenever you like. What should I call you?"
)


class SignInError(Exception):
    """With a message the person can read."""


def _verify(id_token: str) -> dict:
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token as google_tokens

    project = config.firebase_project
    claims = google_tokens.verify_firebase_token(id_token, Request(), audience=project, clock_skew_in_seconds=10)
    if not claims or claims.get("iss") != f"https://securetoken.google.com/{project}" or not claims.get("sub"):
        raise ValueError("wrong issuer")
    return claims


async def verify(id_token: str) -> dict:
    """The checked contents of a Firebase ID token. Only people who signed in with Google get in."""
    if not config.firebase_project:
        raise SignInError("Signing in isn't set up on my server yet.")
    from google.auth.exceptions import TransportError

    try:
        claims = await asyncio.to_thread(_verify, id_token)
    except TransportError:
        log.warning("could not fetch the sign-in certificates")
        raise SignInError("I couldn't check your sign-in just now. Try again in a minute.") from None
    except Exception as exc:
        log.warning("sign-in refused: %s", type(exc).__name__)
        raise SignInError("That sign-in didn't work. Try again.") from None
    # Also when another way of signing in gets switched on in Firebase by accident.
    if (claims.get("firebase") or {}).get("sign_in_provider") != "google.com" or not claims.get("email_verified"):
        log.warning("sign-in refused: not a Google account")
        raise SignInError("You can only sign in with Google.")
    return claims


async def sign_in(claims: dict, timezone: str = "") -> tuple[int, bool]:
    """(user id, whether the account is new)"""
    uid = claims["sub"]
    async with dbmod.system_session() as db:
        existing = (await db.execute(select(Account.id).where(Account.firebase_uid == uid))).scalar()
        if existing:
            return existing, False
        if not config.signups_open:
            raise SignInError("I'm not taking new people right now.")
        account = Account(firebase_uid=uid, email=(claims.get("email") or "")[:320])
        db.add(account)
        try:
            await db.flush()
        except IntegrityError:  # the same person, signing in twice at the same moment
            await db.rollback()
            return (await db.execute(select(Account.id).where(Account.firebase_uid == uid))).scalar_one(), False
        zone = timezone if timezone and is_valid_timezone(timezone) else config.default_timezone
        db.add(Settings(user_id=account.id, timezone=zone, orientation_state="in_progress"))
        await db.commit()
        user_id = account.id
    with tenant.as_user(user_id):
        async with dbmod.session() as db:
            await engine.add_message(db, "assistant", WELCOME)
            await db.commit()
    log.info("a new account was made")
    return user_id, True


async def add_login(claims: dict) -> None:
    """Give the current user a login, so they can get back in on another phone."""
    async with dbmod.system_session() as db:
        taken = (await db.execute(select(Account.id).where(Account.firebase_uid == claims["sub"]))).scalar()
        account = await db.get(Account, tenant.current())
        if taken == account.id:
            return
        if taken:
            raise SignInError("That login already has its own Mr. Slizzle. Use a different one.")
        if account.firebase_uid:
            raise SignInError("You already have a login.")
        account.firebase_uid = claims["sub"]
        account.email = (claims.get("email") or "")[:320]
        await db.commit()


async def login_email() -> str | None:
    """The current user's login, or None when they only have a phone connected with a code."""
    async with dbmod.system_session() as db:
        account = await db.get(Account, tenant.current())
    return (account.email or "Signed in") if account and account.firebase_uid else None


async def _delete_firebase_user(uid: str) -> None:
    import json

    import httpx
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    try:
        credentials = service_account.Credentials.from_service_account_info(
            json.loads(config.firebase_service_account), scopes=["https://www.googleapis.com/auth/identitytoolkit"])
        await asyncio.to_thread(credentials.refresh, Request())
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"https://identitytoolkit.googleapis.com/v1/projects/{credentials.project_id}/accounts:delete",
                headers={"Authorization": f"Bearer {credentials.token}"}, json={"localId": uid})
        if response.status_code != 200:
            log.warning("login could not be deleted at Firebase: HTTP %s", response.status_code)
    except Exception as exc:
        log.warning("login could not be deleted at Firebase: %s", type(exc).__name__)


def personal_tables() -> list:
    """Every table with personal data, those that point at others first."""
    by_table = {m.local_table: m.class_ for m in Base.registry.mappers if issubclass(m.class_, Owned)}
    return [by_table[t] for t in reversed(Base.metadata.sorted_tables) if t in by_table]


async def delete_everything() -> None:
    """Delete the current user's account and all their data. The owner keeps an empty account, because the Telegram bot needs it."""
    user_id = tenant.current()
    owner = user_id == tenant.OWNER_ID
    async with engine.turn_lock(user_id):  # not in the middle of an answer
        async with dbmod.session() as db:
            await gcal.disconnect(db)
            chat_id = (await dbmod.get_settings(db)).chat_id
            for model in personal_tables():
                await db.execute(delete(model))
            await db.commit()
        async with dbmod.system_session() as db:
            account = await db.get(Account, user_id)
            uid = account.firebase_uid
            if owner:
                account.firebase_uid, account.email = None, ""
            else:
                await db.delete(account)
            await db.commit()
        if owner:
            async with dbmod.session() as db:
                (await dbmod.get_settings(db)).chat_id = chat_id
                db.add(CalendarAuth())
                await db.commit()
    if uid:
        await _delete_firebase_user(uid)
    log.info("an account was deleted")
