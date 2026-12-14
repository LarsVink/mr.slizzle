"""The coach engine: builds a request from the database, runs Claude with tools, saves the result.

Each turn is rebuilt from the database, so there is no long conversation to expire:
  tools   = fixed list
  system  = [coach prompt + skills index] + [steady context: notes, goals, habits, summaries]
  messages= short buffer of recent messages + the new message + [live context, scheduler trigger]
Ordered from what changes least to what changes most, because only an unchanged beginning is billed
at the cached price. Cache marks: after each system block, after the last chat message, and (the
automatic one) at the end of the request, so later tool rounds in the same turn reuse all of it.
Within a turn the message list is append-only (thinking blocks are passed back unchanged).
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import anthropic
from sqlalchemy import select, update

from app import db as dbmod
from app import limits, replies, tenant
from app.coach import context as ctxmod
from app.coach import skills
from app.coach.tools import TOOL_DEFINITIONS, ToolContext, describe_args, run_tool
from app.config import config
from app.models import Checkin, RecentMessage, UsageDaily
from app.timeutil import local_today, utcnow

log = logging.getLogger(__name__)

BUFFER_MESSAGES = 30  # at least this many recent messages
BUFFER_STEP = 16  # old messages drop out in blocks of this size, so the cached beginning stays the same for a while
CACHE = {"type": "ephemeral"}  # kept 5 minutes after the last use
# The fixed instructions are the biggest part and never change between turns. Keeping them an hour costs
# more to save (2x instead of 1.25x) but pays off because replies are often 5 to 60 minutes apart.
CACHE_HOUR = {"type": "ephemeral", "ttl": "1h"}
HOUR_WRITE_WEIGHT = 1.6  # price of a one-hour save relative to a five-minute one
BUFFER_HOURS = 48
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
SKIP = "[[SKIP]]"

_PROMPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompt.md")

# One turn at a time per user, so chat and scheduler never interleave in their message buffer.
_turn_locks: dict[int, asyncio.Lock] = {}
# And not too many at once: each one holds a database connection while Claude is thinking.
MAX_TURNS_AT_ONCE = 15
_turn_slots = asyncio.Semaphore(MAX_TURNS_AT_ONCE)


def turn_lock(user_id: int) -> asyncio.Lock:
    return _turn_locks.setdefault(user_id, asyncio.Lock())


def stable_system_prompt() -> str:
    with open(_PROMPT_PATH, encoding="utf-8") as handle:
        template = handle.read()
    return template.replace("{skills_index}", skills.skills_index())


_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=config.anthropic_api_key, max_retries=3, timeout=180.0)
    return _client


def set_client(client: Any) -> None:
    """Swap the client (tests)."""
    global _client
    _client = client


@dataclass
class TurnResult:
    text: str = ""
    replies: list[str] = field(default_factory=list)  # answers to tap
    skipped: bool = False
    notes: dict[str, Any] = field(default_factory=dict)
    tool_calls: list[str] = field(default_factory=list)


async def create_message(*, system, messages, tools=None, effort: str | None = None, max_tokens: int = MAX_TOKENS, usage_sink: list | None = None):
    """One Claude request with server-side refusal fallback.

    Token usage is recorded right away, or added to usage_sink when the caller holds an open
    database transaction and records it after committing.
    """
    kwargs: dict[str, Any] = dict(
        model=config.claude_model,
        max_tokens=max_tokens,
        system=system,
        messages=messages,
        output_config={"effort": effort or config.chat_effort},
        betas=[FALLBACK_BETA],
        fallbacks="default",
    )
    if tools:
        kwargs["tools"] = tools
        kwargs["cache_control"] = CACHE  # tool turns often need another round, which then rereads this one cheaply
    response = await get_client().beta.messages.create(**kwargs)
    if usage_sink is not None:
        usage_sink.append(response)
    else:
        await record_usage(response)
    return response


async def record_usage(response) -> None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    try:
        async with dbmod.session() as db:
            settings = await dbmod.get_settings(db)
            day = local_today(settings.timezone)
            row = await db.get(UsageDaily, (tenant.current(), day))
            if row is None:
                row = UsageDaily(day=day, messages=0, requests=0, input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)
                db.add(row)
            row.requests += 1
            row.input_tokens += usage.input_tokens or 0
            row.output_tokens += usage.output_tokens or 0
            row.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
            written = getattr(usage, "cache_creation_input_tokens", 0) or 0
            hour = getattr(getattr(usage, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0
            # One column, one price: count one-hour saves as the equivalent number of five-minute ones.
            cache_write = round(written - hour + hour * HOUR_WRITE_WEIGHT)
            row.cache_write_tokens += cache_write
            await db.commit()
        if limits.is_guest():
            await limits.add_spend(config.cost_usd(
                input_tokens=usage.input_tokens or 0, output_tokens=usage.output_tokens or 0,
                cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0, cache_write=cache_write,
            ))
    except Exception:
        log.exception("could not record usage")


def _block_to_param(block) -> dict:
    return block.to_dict(exclude_none=True) if hasattr(block, "to_dict") else dict(block)


async def add_message(db, role: str, text: str, *, voice: bool = False, kind: str = "chat", options: list[str] | None = None) -> None:
    """Save a chat message for the current user. Call it inside their turn, or before they have one."""
    last = (await db.execute(select(RecentMessage.seq).order_by(RecentMessage.seq.desc()).limit(1))).scalar() or 0
    db.add(RecentMessage(role=role, text=text, voice=voice, kind=kind, seq=last + 1, replies=options or []))
    await db.flush()


async def _history(db) -> list[dict]:
    since = (utcnow() - timedelta(hours=BUFFER_HOURS)).replace(minute=0, second=0, microsecond=0)
    newest = (await db.execute(select(RecentMessage.seq).order_by(RecentMessage.seq.desc()).limit(1))).scalar() or 0
    first_seq = (newest - BUFFER_MESSAGES + 1) // BUFFER_STEP * BUFFER_STEP
    rows = list((await db.execute(
        select(RecentMessage).where(RecentMessage.created_at >= since, RecentMessage.seq >= first_seq).order_by(RecentMessage.created_at.desc(), RecentMessage.id.desc())
    )).scalars())
    rows.reverse()
    messages: list[dict] = []
    for row in rows:
        text = row.text
        if row.role == "user" and row.voice:
            text = "(spoken) " + text
        if row.role == "assistant":
            text = replies.join(text, row.replies)
            if row.kind == "proactive":
                text = "(sent proactively) " + text
        messages.append({"role": row.role, "content": text})
    if messages and messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": "(Earlier conversation is covered by the summaries in the context.)"})
    return messages


def _refusal_text(settings) -> str:
    contacts = settings.crisis_contacts or "your local emergency number (findahelpline.com lists crisis lines by country)"
    return (
        "I can't help with that one here. If you're going through something hard or feel unsafe, please reach out to "
        f"{contacts}. I'm still here for planning and coaching whenever you want."
    )


async def run_turn(*, user_text: str | None = None, voice: bool = False, trigger: str | None = None, effort: str | None = None, picture: str | None = None) -> TurnResult:
    """Run one coach turn. Either user_text (a message from the user) or trigger (scheduler) is given.

    picture: a JPEG in base64 that goes with user_text. Only this turn sees it; it isn't saved."""
    async with turn_lock(tenant.current()), _turn_slots:
        return await _run_turn(user_text=user_text, voice=voice, trigger=trigger, effort=effort, picture=picture)


async def _run_turn(*, user_text: str | None, voice: bool, trigger: str | None, effort: str | None, picture: str | None) -> TurnResult:
    result = TurnResult()
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)

        if user_text is not None:
            await add_message(db, "user", user_text, voice=voice)
            await db.execute(update(Checkin).where(Checkin.answered_at.is_(None)).values(answered_at=utcnow()))
            await db.commit()

        messages = await _history(db)
        if not messages:
            messages = [{"role": "user", "content": "(No messages yet.)"}]
        messages[-1]["content"] = [{"type": "text", "text": messages[-1]["content"], "cache_control": CACHE}]
        if picture:
            messages[-1]["content"].insert(0, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": picture}})

        steady, live = await ctxmod.build_context(db, settings)
        system = [
            {"type": "text", "text": stable_system_prompt(), "cache_control": CACHE_HOUR},
            {"type": "text", "text": "Current context:\n\n" + steady, "cache_control": CACHE},
        ]
        note = "Current context, live part (from the app, not written by the user):\n\n" + live
        if trigger:
            messages.append({"role": "user", "content": "[No new message from the user. The scheduler started this turn.]"})
            note += "\n\n" + trigger
        elif voice:
            note += "\n\nThe user spoke this message. Your reply will also be read aloud: write for the ear, plain sentences, under about 80 words."
        messages.append({"role": "system", "content": note})
        tool_ctx = ToolContext(db=db, settings=settings)
        responses: list = []
        texts: list[str] = []
        refused = False

        for _round in range(config.max_tool_rounds):
            response = await create_message(system=system, messages=messages, tools=TOOL_DEFINITIONS, effort=effort, usage_sink=responses)
            if response.stop_reason == "refusal":
                log.warning("refusal: %s", getattr(response, "stop_details", None))
                refused = True
                break
            messages.append({"role": "assistant", "content": [_block_to_param(b) for b in response.content]})
            for block in response.content:
                if block.type == "text" and block.text.strip():
                    texts.append(block.text.strip())
            if response.stop_reason == "tool_use":
                tool_results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    output, is_error = await run_tool(tool_ctx, block.name, block.input or {})
                    result.tool_calls.append(f"{block.name}({describe_args(block.input or {})}) -> {'ERROR ' if is_error else ''}{output[:200]}")
                    tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": output, "is_error": is_error})
                messages.append({"role": "user", "content": tool_results})
                continue
            if response.stop_reason == "pause_turn":
                continue
            break
        else:
            log.warning("tool round limit reached")

        if refused:
            text = _refusal_text(settings)
        else:
            text = "\n\n".join(texts).strip()

        if text == SKIP or (trigger and SKIP in text and len(text) < 40):
            result.skipped = True
            await db.commit()
            for response in responses:
                await record_usage(response)
            result.notes = tool_ctx.notes
            return result

        text, result.replies = replies.split(text)
        if not text:
            result.replies = []
            text = "Sorry, I lost my train of thought there. Could you say that again?"
        text = text.replace(SKIP, "").strip()

        await add_message(db, "assistant", text, kind="proactive" if trigger else "chat", options=result.replies)
        await db.commit()
    for response in responses:
        await record_usage(response)
    for call in result.tool_calls:
        # Log only the tool name and whether it failed: arguments and results hold personal notes.
        name = call.split("(", 1)[0]
        log.info("tool: %s%s", name, " (error)" if ") -> ERROR " in call else "")
    result.text = text
    result.notes = tool_ctx.notes
    return result


async def simple_completion(prompt: str, system_text: str, effort: str = "low", max_tokens: int = 4000) -> str:
    """A plain request without tools (summaries)."""
    response = await create_message(
        system=[{"type": "text", "text": system_text}],
        messages=[{"role": "user", "content": prompt}],
        effort=effort,
        max_tokens=max_tokens,
    )
    if response.stop_reason == "refusal":
        return ""
    return "\n".join(b.text for b in response.content if b.type == "text").strip()
