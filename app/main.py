"""Web service: Telegram webhook, Google OAuth callback, health check, and the scheduler."""

from __future__ import annotations

import asyncio
import html
import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app import db as dbmod
from app import gcal, handlers, mobile_api, scheduler, telegram_api
from app.coach import context as ctxmod
from app.config import config
from app.delivery import alert, deliver_proactive
from app.timeutil import utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("coach")
# The HTTP libraries log full request URLs at INFO, and Telegram URLs contain the bot token.
for _name in ("httpx", "httpx2", "httpcore", "httpcore2"):
    logging.getLogger(_name).setLevel(logging.WARNING)

_background: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


@asynccontextmanager
async def lifespan(app: FastAPI):
    missing = config.missing_required()
    if missing:
        log.error("Missing required variables: %s", ", ".join(missing))
    await dbmod.init_db()
    if config.public_base_url and config.telegram_bot_token and config.telegram_webhook_secret:
        try:
            await telegram_api.set_webhook(f"{config.public_base_url}/telegram/webhook", config.telegram_webhook_secret)
            await telegram_api.set_commands()
            log.info("Telegram webhook set to %s/telegram/webhook", config.public_base_url)
        except Exception:
            log.exception("could not set the Telegram webhook")
    else:
        log.warning("No public URL known; the Telegram webhook was not set.")
    scheduler_task = asyncio.create_task(scheduler.run_forever(deliver_proactive, alert))
    yield
    scheduler_task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(mobile_api.router)


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#222}}
h1{{font-size:1.6rem}}h2{{font-size:1.15rem;margin-top:1.6rem}}a{{color:#1a5fb4}}</style>
</head><body>{body}</body></html>"""

_HOME = """
<h1>MrSlizzle</h1>
<p>MrSlizzle is a personal ADHD coach that lives in Telegram. It helps set goals,
breaks them into small steps, reminds you at the right moment and checks in during the day.
It is a private bot for one person, not a public service.</p>
<p>If you connect Google Calendar, the coach reads your upcoming events so it doesn't
plan around things you already have, and it can add time blocks after you agree to them.</p>
<p><a href="/privacy">Privacy policy</a></p>
"""

_PRIVACY = """
<h1>Privacy policy</h1>
<p>Last updated: 10 December 2026</p>
<p>MrSlizzle is a personal coaching bot run for a single user. This page explains what it
stores and why.</p>

<h2>What is stored</h2>
<ul>
<li>Recent chat messages (deleted after 48 hours), short daily and weekly summaries,
and coaching notes the coach writes about what helps.</li>
<li>Goals, steps, habits, reminders and their outcomes.</li>
<li>Settings such as time zone and quiet hours.</li>
<li>If Google Calendar is connected: an access token, stored encrypted.</li>
</ul>

<h2>How it is used</h2>
<p>Messages are sent to Anthropic's Claude API to generate replies. Data is stored in a
database hosted on Railway. Nothing is sold, shared for advertising, or used for anything
other than coaching the user.</p>

<h2>Google user data</h2>
<p>With permission, the bot reads calendar events (titles and times) to plan reminders and
check-ins, and creates calendar events only after the user confirms them. Calendar data is
not stored beyond a short cache of up to 10 minutes and is not shared with anyone except
being included in requests to the Claude API to answer the user.</p>
<p>MrSlizzle's use and transfer of information received from Google APIs adheres to the
<a href="https://developers.google.com/terms/api-services-user-data-policy">Google API
Services User Data Policy</a>, including the Limited Use requirements.</p>

<h2>Your control</h2>
<ul>
<li><code>/export</code> sends you everything that is stored.</li>
<li><code>/forget calendar</code> disconnects Google Calendar and deletes the token.
You can also revoke access at <a href="https://myaccount.google.com/permissions">myaccount.google.com/permissions</a>.</li>
<li><code>/forget everything</code> deletes all stored data.</li>
</ul>

<h2>Contact</h2>
<p>Questions: use the support email shown on the Google sign-in screen.</p>
<p><a href="/">Home</a></p>
"""


@app.get("/", response_class=HTMLResponse)
async def root():
    return HTMLResponse(_PAGE.format(title="MrSlizzle", body=_HOME))


@app.get("/privacy", response_class=HTMLResponse)
async def privacy():
    return HTMLResponse(_PAGE.format(title="MrSlizzle: privacy policy", body=_PRIVACY))


@app.get("/health")
async def health():
    last = scheduler.state["last_tick_at"]
    stale = last is None or (utcnow() - last).total_seconds() > 300
    body = {"ok": not stale or last is None, "scheduler_last_tick": last.isoformat() if last else None}
    return JSONResponse(body, status_code=200 if body["ok"] else 503)


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if not config.telegram_webhook_secret or not secrets.compare_digest(x_telegram_bot_api_secret_token or "", config.telegram_webhook_secret):
        raise HTTPException(status_code=403)
    update = await request.json()
    # Answer Telegram right away; the reply is sent from a background task.
    _spawn(handlers.handle_update(update))
    return {"ok": True}


@app.get("/google/callback", response_class=HTMLResponse)
async def google_callback(state: str = "", code: str = "", error: str = ""):
    if error:
        return HTMLResponse(f"<h2>Not connected</h2><p>Google said: {html.escape(error)}. You can close this page.</p>", status_code=400)
    try:
        async with dbmod.session() as db:
            await gcal.finish_auth(db, state, code)
    except ValueError as exc:
        return HTMLResponse(f"<h2>Not connected</h2><p>{html.escape(str(exc))}</p>", status_code=400)
    except Exception:
        log.exception("Google OAuth failed")
        return HTMLResponse("<h2>Not connected</h2><p>Something went wrong. Ask the coach for a new link.</p>", status_code=500)
    ctxmod.clear_calendar_cache()
    _spawn(alert("Google Calendar is connected. I'll keep your appointments in mind and can add time blocks when you say yes."))
    return HTMLResponse("<h2>Google Calendar connected</h2><p>You can close this page and go back to Telegram.</p>")
