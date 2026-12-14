"""Web service: Telegram webhook, Google OAuth callback, health check, and the scheduler."""

from __future__ import annotations

import asyncio
import html
import logging
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlencode

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import db as dbmod
from app import gcal, handlers, mobile_api, scheduler, telegram_api, tenant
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
<h1>Mr. Slizzle</h1>
<p>Mr. Slizzle is an AI coach for people with ADHD. He lives in an app on your phone, helps set goals,
breaks them into small steps, reminds you at the right moment and checks in during the day.
He is not a therapist or a doctor, and not for emergencies.</p>
<p><a href="/privacy">How he handles your data</a></p>
"""

# Keep this in step with what the app really does: app/models.py, app/accounts.py, app/scheduler.py.
_PRIVACY = """
<h1>Privacy policy</h1>
<p>Last updated: 14 December 2026</p>
<p>Mr. Slizzle is an AI coach. This page explains what is stored about you, who sees it and how to delete it.
He is meant for people of 16 and older.</p>

<h2>What is stored</h2>
<ul>
<li><b>Your login:</b> you sign in with your Google account. We keep your email address and a sign-in number, and never see your Google password.
Google Firebase, which handles signing in, also keeps the name and photo of that Google account.</li>
<li><b>Your chat:</b> recent messages, deleted after about two days.</li>
<li><b>What the coach remembers:</b> short daily and weekly summaries and notes about you and what helps you.
This can include things you tell him about your health, such as your ADHD.</li>
<li><b>What you work on:</b> your task list, goals, steps, habits, reminders and how they went.</li>
<li><b>Places, only if you ask for it:</b> the name you give a place, such as "Gym", and when you last arrived there.
Where it is stays on your phone: your phone compares its own location and only tells us that you arrived or left.
We never receive your location. You can turn this off in the app's settings or in your phone's.</li>
<li><b>Screen time, only if you turn it on:</b> whether it is on, and when he nudged you about it. Which apps you use
stays on your phone: it only tells us that you have been scrolling for about so many minutes, so the coach can nudge you.</li>
<li><b>What you share from other apps:</b> a text or link is kept like any chat message. A picture is read once to answer
you, and is not stored on our server.</li>
<li><b>Settings:</b> such as time zone, quiet hours, the town for your weather and any crisis contacts you give.</li>
<li><b>Your phone:</b> an address for notifications, and when the app was last used.</li>
</ul>

<h2>Who else handles it</h2>
<ul>
<li><b>Anthropic</b> (Claude) receives your messages and the notes above to write the answers.</li>
<li><b>Google Firebase</b> handles signing in and delivers notifications, including their text.</li>
<li><b>Railway</b> hosts the server and the database.</li>
<li><b>Open-Meteo</b> receives the rough location of your town for the weather, without your name.</li>
<li><b>Your phone's speech recognition</b> (usually Google's) turns speech into text. Only the text reaches us.</li>
</ul>
<p>Some of these companies are outside the European Union. Nothing is sold or used for advertising.
The person who runs this server can technically reach the database, as with any small service.</p>

<h2>Google Calendar</h2>
<p>Only if you connect it. Then the coach reads events (titles and times) to plan around them, and creates events
only after a clear yes. The access token is stored encrypted. Calendar data is kept for at most 10 minutes, and is shared
with no one except in requests to the Claude API. Disconnecting in the app deletes the access and gives it back to Google.</p>
<p>The use and transfer of information received from Google APIs adheres to the
<a href="https://developers.google.com/terms/api-services-user-data-policy">Google API
Services User Data Policy</a>, including the Limited Use requirements.</p>

<h2>Your control</h2>
<ul>
<li>Ask the coach what he knows about you, or tell him to forget something.</li>
<li><b>Settings &gt; Delete my account</b> in the app deletes your account and everything above from our database right away.</li>
<li>In Telegram: <code>/export</code> sends you everything stored, <code>/forget everything</code> deletes it.</li>
</ul>

<h2>Contact</h2>
<p>{contact}</p>
<p><a href="/">Home</a></p>
"""


@app.get("/", response_class=HTMLResponse)
async def root():
    return HTMLResponse(_PAGE.format(title="Mr. Slizzle", body=_HOME))


@app.get("/privacy", response_class=HTMLResponse)
async def privacy():
    contact = f"Questions, or a copy of your data: {html.escape(config.contact_email)}" if config.contact_email else "Questions, or a copy of your data: ask the person who gave you the app."
    return HTMLResponse(_PAGE.format(title="Mr. Slizzle: privacy policy", body=_PRIVACY.format(contact=contact)))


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
    if state.startswith(gcal.APP):  # back to the phone that asked, which finishes it (see app.gcal)
        back = {"error": error} if error else {"state": state, "code": code}
        return RedirectResponse(f"{gcal.APP_RETURN}?{urlencode(back)}", status_code=302)
    if error:
        return HTMLResponse(f"<h2>Not connected</h2><p>Google said: {html.escape(error)}. You can close this page.</p>", status_code=400)
    try:
        with tenant.as_user(tenant.OWNER_ID):
            async with dbmod.session() as db:
                await gcal.finish_auth(db, state, code)
    except ValueError as exc:
        return HTMLResponse(f"<h2>Not connected</h2><p>{html.escape(str(exc))}</p>", status_code=400)
    except Exception:
        log.exception("Google OAuth failed")
        return HTMLResponse("<h2>Not connected</h2><p>Something went wrong. Send /calendar for a new link.</p>", status_code=500)
    ctxmod.clear_calendar_cache()
    _spawn(alert("Google Calendar is connected. I'll keep your appointments in mind and can add time blocks when you say yes."))
    return HTMLResponse("<h2>Google Calendar connected</h2><p>You can close this page and go back to Telegram.</p>")
