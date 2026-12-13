from datetime import date, datetime, timedelta

from sqlalchemy import select

from app import db as dbmod
from app import scheduler, weather
from app.models import Commitment, Reminder
from app.timeutil import to_utc
from tests.conftest import text_message
from tests.test_coach import _tool

TZ = "Europe/Berlin"
DAY = date(2026, 12, 11)


def _sample_forecast():
    hours = [f"2026-12-11T{h:02d}:00" for h in range(24)]
    return {
        "daily": {
            "time": ["2026-12-11"], "weather_code": [61], "temperature_2m_min": [1.4], "temperature_2m_max": [6.6],
            "precipitation_probability_max": [80], "precipitation_sum": [3.2], "wind_speed_10m_max": [22.4],
            "sunrise": ["2026-12-11T08:12"], "sunset": ["2026-12-11T16:31"],
        },
        "hourly": {
            "time": hours,
            "temperature_2m": [2 + h * 0.2 for h in range(24)],
            "apparent_temperature": [h * 0.2 - 1 for h in range(24)],
            "precipitation_probability": [10 if h < 12 else 80 for h in range(24)],
            "weather_code": [3 if h < 12 else 61 for h in range(24)],
        },
    }


def test_weather_description_splits_the_day():
    text = weather.describe(_sample_forecast(), "Luxembourg, Luxembourg")
    assert "light rain, 1 to 7°C" in text and "rain up to 80%" in text and "sunset 16:31" in text
    assert "morning: overcast" in text and "rain chance 10%" in text
    assert "afternoon: light rain" in text


async def test_settings_save_brief_time_and_place(with_chat, monkeypatch):
    async def fake_geocode(name):
        assert name == "Esch"
        return "Esch-sur-Alzette, Luxembourg", 49.5, 5.98

    monkeypatch.setattr(weather, "geocode", fake_geocode)
    _, err = await _tool("update_settings", {"morning_brief": "8.30"})
    assert err
    text, err = await _tool("update_settings", {"morning_brief": "7:45", "weather_place": "Esch"})
    assert not err and "Esch-sur-Alzette" in text
    async with dbmod.session() as db:
        assert await dbmod.kv_get(db, "brief_time") == "07:45"
        assert await weather.get_place(db) == ("Esch-sur-Alzette, Luxembourg", 49.5, 5.98)


async def test_brief_planned_once_and_respects_off(with_chat):
    early = to_utc(datetime(2026, 12, 11, 3, 0), TZ)
    due = await scheduler.plan_brief_for_day(DAY, early)
    assert due == to_utc(datetime(2026, 12, 11, 8, 15), TZ)
    assert await scheduler.plan_brief_for_day(DAY, early) is None  # already planned
    # moving it replaces today's brief instead of adding a second one
    await _tool("update_settings", {"morning_brief": "09:00"})
    assert await scheduler.plan_brief_for_day(DAY, early, replan=True) == to_utc(datetime(2026, 12, 11, 9, 0), TZ)
    async with dbmod.session() as db:
        pending = (await db.execute(select(Reminder).where(Reminder.kind == "brief", Reminder.status == "pending"))).scalars().all()
        assert len(pending) == 1
    await _tool("update_settings", {"morning_brief": "off"})
    assert await scheduler.plan_brief_for_day(DAY, early, replan=True) is None
    async with dbmod.session() as db:
        assert not (await db.execute(select(Reminder).where(Reminder.kind == "brief", Reminder.status == "pending"))).scalars().all()


async def test_brief_time_already_passed_waits_for_tomorrow(with_chat):
    late = to_utc(datetime(2026, 12, 11, 14, 0), TZ)
    assert await scheduler.plan_brief_for_day(DAY, late) is None


async def test_brief_is_written_from_calendar_tasks_and_weather(with_chat, fake_claude, monkeypatch):
    calls = fake_claude([text_message("Rainy one. Dentist at 10:00. Start with the email.")])
    async with dbmod.session() as db:
        await weather.set_place(db, "Luxembourg, Luxembourg", 49.61, 6.13)
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        db.add(Commitment(plan="send the tax email", due_at=to_utc(datetime(2026, 12, 11, 11, 0), TZ)))
        await db.commit()

    async def fake_forecast(lat, lon, tz, days=1):
        assert (lat, lon) == (49.61, 6.13)
        return _sample_forecast()

    monkeypatch.setattr(weather, "forecast", fake_forecast)
    await scheduler.plan_brief_for_day(DAY, to_utc(datetime(2026, 12, 11, 3, 0), TZ))
    sent = []

    async def deliver(text, kind, options=()):
        sent.append((kind, text))
        return True

    at = to_utc(datetime(2026, 12, 11, 8, 15), TZ)
    monkeypatch.setattr(scheduler, "utcnow", lambda: at)
    assert await scheduler.tick(deliver, now=at) == ["sent"]
    assert sent == [("brief", "Rainy one. Dentist at 10:00. Start with the email.")]
    trigger = str(calls.calls[0])
    assert "Morning brief" in trigger and "send the tax email" in trigger and "Weather for Luxembourg" in trigger
    async with dbmod.session() as db:
        assert not (await db.execute(select(Reminder).where(Reminder.kind == "followup"))).scalars().all()


async def test_weather_report_never_raises(with_chat, monkeypatch):
    async def broken(*a, **k):
        raise weather.WeatherError("down")

    monkeypatch.setattr(weather, "forecast", broken)
    async with dbmod.session() as db:
        assert "no place saved" in await weather.report(db, TZ)
        await weather.set_place(db, "Luxembourg, Luxembourg", 49.61, 6.13)
        assert "could not be fetched" in await weather.report(db, TZ)
