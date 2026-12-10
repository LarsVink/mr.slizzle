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
from app import gcal, handlers, scheduler, telegram_api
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


@app.get("/")
async def root():
    return {"ok": True}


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
