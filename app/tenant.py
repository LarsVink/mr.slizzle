"""Whose data is being worked on.

Every chat message, scheduled job and app request runs "as" one user. Database sessions pick the
user up from here and only ever see that user's rows (see app.db). Nothing falls back to a default
user: work that forgets to say who it is for fails instead of touching someone else's data.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

# The first account. It owns the Telegram bot, the calendar connection and the bill.
OWNER_ID = 1

_current: ContextVar[int | None] = ContextVar("current_user", default=None)


class NoUser(RuntimeError):
    """Personal data was asked for without saying whose."""


def current_or_none() -> int | None:
    return _current.get()


def current() -> int:
    user_id = current_or_none()
    if user_id is None:
        raise NoUser("no user is set for this work")
    return user_id


def set_current(user_id: int) -> None:
    """For the rest of this task (one web request). Use as_user() anywhere else."""
    _current.set(user_id)


@contextmanager
def as_user(user_id: int):
    token = _current.set(user_id)
    try:
        yield
    finally:
        _current.reset(token)
