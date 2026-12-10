import random
from datetime import date, datetime, timedelta

import pytest

from app import db as dbmod
from app.coach import memory_store, skills
from app.coach.tools import HANDLERS, TOOL_DEFINITIONS
from app.models import Settings
from app.scheduler import pick_checkin_times
from app.timeutil import in_quiet_hours, next_quiet_end, to_local, to_utc


def test_quiet_hours_midnight_to_eight():
    tz = "Europe/Berlin"
    assert in_quiet_hours(to_utc(datetime(2026, 12, 10, 2, 0), tz), tz, "00:00", "08:00")
    assert in_quiet_hours(to_utc(datetime(2026, 12, 10, 0, 0), tz), tz, "00:00", "08:00")
    assert not in_quiet_hours(to_utc(datetime(2026, 12, 10, 8, 0), tz), tz, "00:00", "08:00")
    assert not in_quiet_hours(to_utc(datetime(2026, 12, 10, 23, 59), tz), tz, "00:00", "08:00")
    # a window that wraps past midnight
    assert in_quiet_hours(to_utc(datetime(2026, 12, 10, 23, 0), tz), tz, "22:00", "07:00")
    end = next_quiet_end(to_utc(datetime(2026, 12, 10, 2, 0), tz), tz, "08:00")
    assert to_local(end, tz).hour == 8 and to_local(end, tz).day == 10


def test_checkin_times_random_spaced_and_free():
    s = Settings(timezone="Europe/Berlin", quiet_start="00:00", quiet_end="08:00", checkin_window_start="08:30", checkin_window_end="19:30", checkins_min=1, checkins_max=2)
    day = date(2026, 12, 11)
    tz = s.timezone
    busy = [(to_utc(datetime(2026, 12, 11, 9, 0), tz), to_utc(datetime(2026, 12, 11, 12, 0), tz))]
    now = to_utc(datetime(2026, 12, 11, 3, 0), tz)
    counts = set()
    for seed in range(200):
        times = pick_checkin_times(day, s, busy, now, random.Random(seed))
        counts.add(len(times))
        local = [to_local(t, tz) for t in times]
        for t in local:
            assert (t.hour, t.minute) >= (8, 30) and (t.hour, t.minute) <= (19, 30)
            assert not (datetime(2026, 12, 11, 8, 50).time() <= t.time().replace(tzinfo=None) <= datetime(2026, 12, 11, 12, 10).time())
        if len(times) == 2:
            assert times[1] - times[0] >= timedelta(hours=3)
    assert counts == {1, 2}


def test_checkin_times_late_start_only_future():
    s = Settings(timezone="Europe/Berlin", quiet_start="00:00", quiet_end="08:00", checkin_window_start="08:30", checkin_window_end="19:30", checkins_min=2, checkins_max=2)
    tz = s.timezone
    now = to_utc(datetime(2026, 12, 11, 19, 20), tz)
    assert pick_checkin_times(date(2026, 12, 11), s, [], now, random.Random(1)) == []


def test_tool_definitions_have_handlers():
    names = [t["name"] for t in TOOL_DEFINITIONS]
    assert len(names) == len(set(names))
    assert set(names) == set(HANDLERS)
    for t in TOOL_DEFINITIONS:
        if "input_schema" in t:
            schema = t["input_schema"]
            assert schema["type"] == "object"
            for req in schema["required"]:
                assert req in schema["properties"]


def test_skills_load_with_summaries():
    skills.load_skills.cache_clear()
    loaded = skills.load_skills()
    assert len(loaded) == 16
    for skill in loaded.values():
        assert skill.summary, skill.name
        assert "## " in skill.body
    assert "habit-restart" in skills.skills_index()
    with pytest.raises(KeyError):
        skills.read_skill("nope")


async def test_memory_store_commands(database):
    async with dbmod.session() as db:
        assert "Created" in await memory_store.execute(db, {"command": "create", "path": "/memories/profile.md", "file_text": "Name: Sam\nWorks nights"})
        assert "Works nights" in await memory_store.execute(db, {"command": "view", "path": "/memories/profile.md"})
        await memory_store.execute(db, {"command": "str_replace", "path": "/memories/profile.md", "old_str": "Works nights", "new_str": "Works days"})
        await memory_store.execute(db, {"command": "insert", "path": "/memories/profile.md", "insert_line": 1, "insert_text": "Likes walks"})
        view = await memory_store.execute(db, {"command": "view", "path": "/memories/profile.md"})
        assert "Likes walks" in view and "Works days" in view
        listing = await memory_store.execute(db, {"command": "view", "path": "/memories"})
        assert "/memories/profile.md" in listing
        await memory_store.execute(db, {"command": "rename", "old_path": "/memories/profile.md", "new_path": "/memories/me.md"})
        await db.flush()
        assert "/memories/me.md" in await memory_store.execute(db, {"command": "view", "path": "/memories"})
        with pytest.raises(memory_store.MemoryError_):
            await memory_store.execute(db, {"command": "view", "path": "/etc/passwd"})
        with pytest.raises(memory_store.MemoryError_):
            await memory_store.execute(db, {"command": "create", "path": "/memories/../x.md", "file_text": "x"})
        assert "Deleted" in await memory_store.execute(db, {"command": "delete", "path": "/memories/me.md"})
        await db.commit()


def test_webhook_secret_drops_characters_telegram_rejects(monkeypatch):
    from app.config import Config

    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "abc-DEF_123+/xyz==")
    assert Config().telegram_webhook_secret == "abc-DEF_123xyz"


def test_http_request_logs_are_silenced():
    import logging

    import app.main  # noqa: F401

    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


async def test_home_and_privacy_pages_are_public():
    from app.main import privacy, root

    home = await root()
    assert b"/privacy" in home.body
    page = await privacy()
    assert b"Limited Use" in page.body and b"/forget everything" in page.body


async def test_telegram_call_retries_when_connection_fails(monkeypatch):
    import httpx
    import pytest

    from app import telegram_api

    monkeypatch.setattr(telegram_api, "RETRY_DELAYS", (0, 0))
    attempts = []

    async def flaky_post(self, url, json=None):
        attempts.append(url)
        if len(attempts) < 3:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    monkeypatch.setattr(httpx.AsyncClient, "post", flaky_post)
    assert await telegram_api.call("sendMessage", chat_id=1, text="hi") == {"message_id": 1}
    assert len(attempts) == 3

    attempts.clear()

    async def dead_post(self, url, json=None):
        attempts.append(url)
        raise httpx.ConnectError("boom")

    monkeypatch.setattr(httpx.AsyncClient, "post", dead_post)
    with pytest.raises(RuntimeError) as err:
        await telegram_api.call("sendMessage", chat_id=1, text="hi")
    assert len(attempts) == 3 and "api.telegram.org" not in str(err.value)
