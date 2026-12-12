"""Database tables.

All datetimes are stored as naive UTC (see app.timeutil.utcnow). The app has exactly
one user, so no table carries a user id.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.timeutil import utcnow


class Base(DeclarativeBase):
    pass


class Settings(Base):
    """A single row (id=1) with the user's preferences."""

    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    quiet_start: Mapped[str] = mapped_column(String(5), default="00:00")
    quiet_end: Mapped[str] = mapped_column(String(5), default="08:00")
    checkin_window_start: Mapped[str] = mapped_column(String(5), default="08:30")
    checkin_window_end: Mapped[str] = mapped_column(String(5), default="19:30")
    checkins_min: Mapped[int] = mapped_column(Integer, default=1)
    checkins_max: Mapped[int] = mapped_column(Integer, default=2)
    followups: Mapped[int] = mapped_column(Integer, default=3)
    # "spoken" = voice reply only when the user spoke, "always", "never"
    voice_mode: Mapped[str] = mapped_column(String(16), default="spoken")
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    # "not_started", "in_progress", "done"
    orientation_state: Mapped[str] = mapped_column(String(16), default="not_started")
    orientation_done_steps: Mapped[list] = mapped_column(JSON, default=list)
    crisis_contacts: Mapped[str] = mapped_column(Text, default="")


class KeyValue(Base):
    """Small bits of app state, e.g. when the nightly job last ran."""

    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class RecentMessage(Base):
    """Short-lived buffer of chat messages. Deleted after 48 hours by the nightly job."""

    __tablename__ = "recent_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    role: Mapped[str] = mapped_column(String(16))  # "user" or "assistant"
    text: Mapped[str] = mapped_column(Text)
    voice: Mapped[bool] = mapped_column(Boolean, default=False)
    kind: Mapped[str] = mapped_column(String(16), default="chat")  # "chat" or "proactive"
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Summary(Base):
    __tablename__ = "summaries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16))  # "daily" or "weekly"
    period_start: Mapped[date] = mapped_column(Date, index=True)
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MemoryNote(Base):
    """Files for Claude's memory tool, stored in the database."""

    __tablename__ = "memory_notes"

    path: Mapped[str] = mapped_column(String(255), primary_key=True)
    content: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Goal(Base):
    __tablename__ = "goals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255))
    why: Mapped[str] = mapped_column(Text, default="")
    done_looks_like: Mapped[str] = mapped_column(Text, default="")
    # "active", "later", "completed", "dropped"
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    checkback_count: Mapped[int] = mapped_column(Integer, default=0)
    next_checkback_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Step(Base):
    __tablename__ = "steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open")  # "open", "done", "dropped"
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Commitment(Base):
    """An if-then plan with a time, and what happened."""

    __tablename__ = "commitments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("goals.id", ondelete="SET NULL"), nullable=True)
    habit_id: Mapped[int | None] = mapped_column(ForeignKey("habits.id", ondelete="SET NULL"), nullable=True)
    plan: Mapped[str] = mapped_column(Text)
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    # None (open), "done", "partly", "not_done", "rescheduled"
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    obstacle: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Habit(Base):
    __tablename__ = "habits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))
    why: Mapped[str] = mapped_column(Text, default="")
    times_per_week: Mapped[int] = mapped_column(Integer, default=7)
    cue: Mapped[str] = mapped_column(Text, default="")  # when / where / after what
    smallest_version: Mapped[str] = mapped_column(Text, default="")
    # "active", "lapsed", "paused", "retired"
    state: Mapped[str] = mapped_column(String(16), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    state_changed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    revisit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # for paused habits
    next_nudge_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # for lapsed habits
    nudge_count: Mapped[int] = mapped_column(Integer, default=0)


class HabitLog(Base):
    __tablename__ = "habit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id", ondelete="CASCADE"), index=True)
    done_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    note: Mapped[str] = mapped_column(Text, default="")


class HabitLapse(Base):
    """One gap between dropping a habit and restarting it."""

    __tablename__ = "habit_lapses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)  # when the first missed occurrence was due
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    restart_note: Mapped[str] = mapped_column(Text, default="")


class Reminder(Base):
    """Anything the scheduler sends: check-ins, follow-ups, reminders, commitment nudges."""

    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # "checkin", "followup", "reminder", "commitment", "weekly_review"
    kind: Mapped[str] = mapped_column(String(16), index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    # "pending", "sending", "sent", "cancelled", "skipped"
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    repeat: Mapped[str] = mapped_column(String(16), default="none")  # "none", "daily", "weekdays", "weekly"
    follow_up: Mapped[bool] = mapped_column(Boolean, default=True)
    chain_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    followup_index: Mapped[int] = mapped_column(Integer, default=0)
    commitment_id: Mapped[int | None] = mapped_column(ForeignKey("commitments.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Checkin(Base):
    """Each proactive message that expected an answer, and whether it got one."""

    __tablename__ = "checkins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reminder_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(16))
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    topics: Mapped[list] = mapped_column(JSON, default=list)


class UsageDaily(Base):
    __tablename__ = "usage_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(BigInteger, default=0)


class CalendarAuth(Base):
    """A single row (id=1) with the encrypted Google credentials."""

    __tablename__ = "calendar_auth"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    encrypted_credentials: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_state: Mapped[str | None] = mapped_column(String(128), nullable=True)
    code_verifier: Mapped[str | None] = mapped_column(String(256), nullable=True)
    connected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AppDevice(Base):
    """A phone with the app. Only a hash of its key is stored."""

    __tablename__ = "app_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(80), default="Phone")
    platform: Mapped[str] = mapped_column(String(16), default="")
    push_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ProcessedUpdate(Base):
    """Telegram update ids already handled, so a resent update is not answered twice."""

    __tablename__ = "processed_updates"

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
