"""Speech to text and text to speech, using OpenAI's audio API.

Telegram voice messages are OGG/Opus. Replies are converted to OGG/Opus with ffmpeg so they
show up as a playable voice bubble.
"""

from __future__ import annotations

import asyncio
import logging
import re

from app.config import config

log = logging.getLogger(__name__)

MAX_TTS_CHARS = 1500

_client = None


def _openai():
    global _client
    if _client is None:
        from openai import AsyncOpenAI

        _client = AsyncOpenAI(api_key=config.openai_api_key)
    return _client


async def transcribe(ogg_bytes: bytes) -> str:
    response = await _openai().audio.transcriptions.create(
        model=config.stt_model,
        file=("voice.ogg", ogg_bytes, "audio/ogg"),
        language="en",
    )
    return (response.text or "").strip()


def speakable(text: str) -> str:
    """Strip things that sound bad read aloud."""
    text = re.sub(r"https?://\S+", "the link I sent", text)
    text = re.sub(r"[*_`#>]", "", text)
    text = re.sub(r"^\s*[-•]\s*", "", text, flags=re.M)
    return text[:MAX_TTS_CHARS]


async def synthesize(text: str) -> bytes:
    response = await _openai().audio.speech.create(
        model=config.tts_model,
        voice=config.tts_voice,
        input=speakable(text),
        instructions="Warm, calm and encouraging, like a supportive coach. Natural pace.",
        response_format="opus",
    )
    audio = response.content if hasattr(response, "content") else await response.aread()
    return await to_ogg_opus(audio)


async def to_ogg_opus(audio: bytes) -> bytes:
    """Re-wrap any audio as OGG/Opus mono, which Telegram shows as a voice message."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
            "-ac", "1", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        log.warning("ffmpeg not found; sending audio as returned")
        return audio
    out, err = await proc.communicate(audio)
    if proc.returncode != 0 or not out:
        log.warning("ffmpeg failed: %s", err.decode(errors="ignore")[:300])
        return audio
    return out
