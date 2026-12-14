"""All settings come from environment variables (Railway "Variables")."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value else default


def _float(name: str, default: float) -> float:
    value = _env(name)
    return float(value) if value else default


def _webhook_secret() -> str:
    # Telegram allows only A-Z, a-z, 0-9, "_" and "-" (1-256 chars); drop anything else, such as base64 "=" padding.
    raw = _env("TELEGRAM_WEBHOOK_SECRET", "") or ""
    return re.sub(r"[^A-Za-z0-9_-]", "", raw)[:256]


def _database_url() -> str:
    url = _env("DATABASE_URL", "sqlite+aiosqlite:///./coach.db")
    # Railway gives "postgresql://..."; SQLAlchemy async needs the asyncpg driver.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]
    return url


def _public_base_url() -> str | None:
    url = _env("PUBLIC_BASE_URL")
    if url:
        return url.rstrip("/")
    railway_domain = _env("RAILWAY_PUBLIC_DOMAIN")
    if railway_domain:
        return f"https://{railway_domain}"
    return None


@dataclass(frozen=True)
class Config:
    # Telegram
    telegram_bot_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN", "") or "")
    telegram_webhook_secret: str = field(default_factory=_webhook_secret)
    allowed_telegram_user_id: int = field(default_factory=lambda: _int("ALLOWED_TELEGRAM_USER_ID", 0))

    # Claude
    anthropic_api_key: str | None = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    claude_model: str = field(default_factory=lambda: _env("CLAUDE_MODEL", "claude-sonnet-5-5") or "claude-sonnet-5-5")
    chat_effort: str = field(default_factory=lambda: _env("CHAT_EFFORT", "low") or "low")
    deep_effort: str = field(default_factory=lambda: _env("DEEP_EFFORT", "medium") or "medium")
    max_tool_rounds: int = field(default_factory=lambda: _int("MAX_TOOL_ROUNDS", 12))
    # USD per million tokens, used only for the /cost estimate.
    price_input: float = field(default_factory=lambda: _float("PRICE_INPUT_PER_MTOK", 2.0))
    price_output: float = field(default_factory=lambda: _float("PRICE_OUTPUT_PER_MTOK", 10.0))
    price_cache_read: float = field(default_factory=lambda: _float("PRICE_CACHE_READ_PER_MTOK", 0.10))
    price_cache_write: float = field(default_factory=lambda: _float("PRICE_CACHE_WRITE_PER_MTOK", 2.50))

    # Speech (OpenAI)
    openai_api_key: str | None = field(default_factory=lambda: _env("OPENAI_API_KEY"))
    stt_model: str = field(default_factory=lambda: _env("STT_MODEL", "gpt-4o-mini-transcribe") or "gpt-4o-mini-transcribe")
    tts_model: str = field(default_factory=lambda: _env("TTS_MODEL", "gpt-4o-mini-tts") or "gpt-4o-mini-tts")
    tts_voice: str = field(default_factory=lambda: _env("TTS_VOICE", "nova") or "nova")

    # Google Calendar
    google_client_id: str | None = field(default_factory=lambda: _env("GOOGLE_CLIENT_ID"))
    google_client_secret: str | None = field(default_factory=lambda: _env("GOOGLE_CLIENT_SECRET"))
    # Until Google has approved the app, only its test users can connect. Set this after that, so he offers it to everyone.
    calendar_approved: bool = field(default_factory=lambda: (_env("CALENDAR_APPROVED", "false") or "false").lower() in ("true", "1", "yes", "on"))

    # Phone app notifications (Firebase service account key, as JSON)
    firebase_service_account: str | None = field(default_factory=lambda: _env("FIREBASE_SERVICE_ACCOUNT"))

    # Other people who sign up in the app (the owner has no limits and pays for everyone)
    signups_open: bool = field(default_factory=lambda: (_env("SIGNUPS_OPEN", "true") or "true").lower() in ("true", "1", "yes", "on"))
    guest_daily_messages: int = field(default_factory=lambda: _int("GUEST_DAILY_MESSAGES", 40))
    guest_daily_budget_usd: float = field(default_factory=lambda: _float("GUEST_DAILY_BUDGET_USD", 5.0))
    contact_email: str | None = field(default_factory=lambda: _env("CONTACT_EMAIL"))

    # Storage and web
    database_url: str = field(default_factory=_database_url)
    token_encryption_key: str | None = field(default_factory=lambda: _env("TOKEN_ENCRYPTION_KEY"))
    public_base_url: str | None = field(default_factory=_public_base_url)
    default_timezone: str = field(default_factory=lambda: _env("DEFAULT_TIMEZONE", "UTC") or "UTC")

    # Paths
    skills_dir: str = field(default_factory=lambda: _env("SKILLS_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills")) or "skills")

    @property
    def voice_enabled(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def calendar_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret and self.public_base_url and self.token_encryption_key)

    @property
    def firebase_project(self) -> str | None:
        try:
            return json.loads(self.firebase_service_account or "{}").get("project_id")
        except ValueError:
            return None

    def cost_usd(self, *, input_tokens: int, output_tokens: int, cache_read: int, cache_write: int) -> float:
        return (
            input_tokens * self.price_input + output_tokens * self.price_output
            + cache_read * self.price_cache_read + cache_write * self.price_cache_write
        ) / 1_000_000

    def missing_required(self) -> list[str]:
        missing = []
        if not self.telegram_bot_token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not self.telegram_webhook_secret:
            missing.append("TELEGRAM_WEBHOOK_SECRET")
        if not self.allowed_telegram_user_id:
            missing.append("ALLOWED_TELEGRAM_USER_ID")
        if not self.anthropic_api_key:
            missing.append("ANTHROPIC_API_KEY")
        return missing


config = Config()
