import base64
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from sqlalchemy import select

from app import db as dbmod
from app import delivery, gcal, scheduler, screentime, tenant
from app.coach import context
from app.coach.tools import ToolContext, run_tool
from app.config import config
from app.models import CalendarAuth, RecentMessage, Reminder
from app.timeutil import utcnow
from tests.conftest import text_message
from tests.test_accounts import _sign_in, _user_id, client  # noqa: F401
from tests.test_tasks import phone, rows  # noqa: F401

JPEG = base64.b64encode(b"\xff\xd8\xff\xe0 not really").decode()


class FakeFlow:
    """Stands in for Google's library: every code is accepted, and names the calendar it opens."""

    scope: object = gcal.SCOPES

    def __init__(self, state=None):
        self.state, self.code_verifier = state, "verifier"

    def authorization_url(self, **_):
        return f"https://google.test/auth?state={self.state}", self.state

    def fetch_token(self, code):
        if code == "bad":
            raise RuntimeError("invalid_grant")
        expiry = datetime(2020, 1, 1) if code == "old" else datetime(2099, 1, 1)
        self.credentials = Credentials("access-" + code, refresh_token="refresh-" + code, token_uri="https://x", client_id="a", client_secret="b", scopes=gcal.SCOPES, expiry=expiry)
        self.oauth2session = SimpleNamespace(token={"scope": self.scope})


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setattr(gcal, "config", type(config)(google_client_id="a", google_client_secret="b", token_encryption_key=Fernet.generate_key().decode(), public_base_url="https://x"))
    monkeypatch.setattr(gcal, "_flow", FakeFlow)
    monkeypatch.setattr(FakeFlow, "scope", gcal.SCOPES)
    given_back = []

    class Http:
        def __init__(self, **_): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *_): ...
        async def post(self, url, data):
            given_back.append(data["token"])
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(gcal, "httpx", SimpleNamespace(AsyncClient=Http))
    context.clear_calendar_cache()
    yield given_back
    context.clear_calendar_cache()


async def _start(client, headers):  # noqa: F811
    url = (await client.post("/api/calendar/connect", headers=headers)).json()["url"]
    return parse_qs(urlparse(url).query)["state"][0]


@pytest.mark.no_user
async def test_everyone_connects_their_own_calendar(client, google, monkeypatch):  # noqa: F811
    ann, bob = await _sign_in(client, "ann"), await _sign_in(client, "bob")
    assert (await client.get("/api/connections", headers=ann)).json() == {"calendar": "off", "telegram": None}
    state = await _start(client, ann)
    # Google sends the browser here, and that hands it to the app without finishing anything.
    back = await client.get("/google/callback", params={"state": state, "code": "ann&x"})
    assert back.status_code == 302 and back.headers["location"] == f"mrslizzle-calendar://done?state={state}&code=ann%26x"
    assert (await client.get("/api/connections", headers=ann)).json()["calendar"] == "off"
    done = await client.post("/api/calendar/finish", json={"state": state, "code": "ann"}, headers=ann)
    assert done.json()["calendar"] == "on"
    assert (await client.get("/api/connections", headers=bob)).json()["calendar"] == "off"
    assert (await client.post("/api/calendar/finish", json={"state": state, "code": "ann"}, headers=ann)).status_code == 409  # works once

    with tenant.as_user(await _user_id("ann")):
        async with dbmod.session() as db:
            assert (await gcal._credentials(db)).token == "access-ann"
    with tenant.as_user(await _user_id("bob")):
        async with dbmod.session() as db:
            with pytest.raises(gcal.NotConnected):
                await gcal._credentials(db)
    async with dbmod.system_session() as db:
        stored = [c for c in (await db.execute(select(CalendarAuth.encrypted_credentials))).scalars() if c]
    assert len(stored) == 1 and "refresh-ann" not in stored[0]

    assert (await client.delete("/api/calendar", headers=bob)).json()["calendar"] == "off" and google == []
    assert (await client.delete("/api/calendar", headers=ann)).json()["calendar"] == "off" and google == ["refresh-ann"]


@pytest.mark.no_user
async def test_a_connect_link_sent_to_someone_else_opens_nothing(client, google):  # noqa: F811
    ann, bob = await _sign_in(client, "ann"), await _sign_in(client, "bob")
    state = await _start(client, ann)  # ann sends her link to bob, who signs in with his own Google account
    assert (await client.get("/google/callback", params={"state": state, "code": "bob"})).status_code == 302
    assert (await client.post("/api/calendar/finish", json={"state": state, "code": "bob"}, headers=bob)).status_code == 409
    for who in (ann, bob):
        assert (await client.get("/api/connections", headers=who)).json()["calendar"] == "off"
    # And a guest's state never finishes as the owner, whatever it starts with.
    assert (await client.get("/google/callback", params={"state": "link." + state[4:], "code": "bob"})).status_code == 400
    with tenant.as_user(await _user_id("ann")):
        async with dbmod.session() as db:
            with pytest.raises(gcal.NotConfigured):
                await gcal.start_auth(db, gcal.LINK)


@pytest.mark.no_user
async def test_calendar_problems_have_a_way_back(client, google, monkeypatch):  # noqa: F811
    ann = await _sign_in(client, "ann")
    finish = lambda state, code: client.post("/api/calendar/finish", json={"state": state, "code": code}, headers=ann)  # noqa: E731
    assert (await client.get("/google/callback", params={"state": await _start(client, ann), "error": "access_denied"})).headers["location"] == "mrslizzle-calendar://done?error=access_denied"
    assert (await finish(await _start(client, ann), "bad")).status_code == 502
    monkeypatch.setattr(FakeFlow, "scope", "openid email")
    answer = await finish(await _start(client, ann), "ann")
    assert answer.status_code == 409 and "box ticked" in answer.json()["detail"]
    monkeypatch.setattr(FakeFlow, "scope", "openid " + gcal.SCOPES[0])

    def refresh(self, request):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(Credentials, "refresh", refresh)
    assert (await finish(await _start(client, ann), "old")).json()["calendar"] == "again"
    assert (await client.get("/api/connections", headers=ann)).json()["calendar"] == "again"
    with tenant.as_user(await _user_id("ann")):
        async with dbmod.session() as db:
            assert "connection has ended" in await context.calendar_block(db, await dbmod.get_settings(db))

    def offline(self, request):
        raise RefreshError("Connection reset")

    monkeypatch.setattr(Credentials, "refresh", offline)
    assert (await finish(await _start(client, ann), "old")).json()["calendar"] == "on"  # a hiccup doesn't disconnect it


@pytest.mark.no_user
async def test_deleting_an_account_gives_calendar_access_back(client, google):  # noqa: F811
    ann = await _sign_in(client, "ann")
    await client.post("/api/calendar/finish", json={"state": await _start(client, ann), "code": "ann"}, headers=ann)
    assert (await client.delete("/api/account", headers=ann)).status_code == 200
    assert google == ["refresh-ann"]


@pytest.mark.no_user
async def test_he_only_offers_a_calendar_to_those_who_can_connect_one(client, google, monkeypatch):  # noqa: F811
    await _sign_in(client, "ann")
    for user, quiet in ((tenant.OWNER_ID, False), (await _user_id("ann"), True)):
        with tenant.as_user(user):
            async with dbmod.session() as db:
                assert ("Don't bring it up" in await context.calendar_block(db, await dbmod.get_settings(db))) is quiet
                assert gcal.offered() is not quiet


async def test_telegram_can_be_a_backup_for_nudges(phone, with_chat, monkeypatch):  # noqa: F811
    sent, on_phone = [], [1]

    async def telegram(chat_id, text, **_):
        sent.append(text)

    async def push(*_):
        return on_phone[0]

    monkeypatch.setattr(delivery, "send_reply", telegram)
    monkeypatch.setattr(delivery.push, "send", push)
    assert (await phone("GET", "/connections"))["telegram"] == "always"
    assert await delivery.deliver_proactive("one", "reminder") and sent == ["one"]
    assert (await phone("PUT", "/telegram", {"nudges": "backup"}))["telegram"] == "backup"
    assert await delivery.deliver_proactive("two", "reminder") and sent == ["one"]
    on_phone[0] = 0
    assert await delivery.deliver_proactive("three", "reminder") and sent == ["one", "three"]


async def _all_day():
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        settings.checkin_window_start, settings.checkin_window_end = "00:00", "23:59"
        await db.commit()


async def test_scrolling_gets_a_nudge_only_when_it_helps(phone, with_chat, fake_claude, monkeypatch):  # noqa: F811
    await _all_day()
    seen = lambda: phone("POST", "/screen-time/noticed", {"minutes": 41})  # noqa: E731
    await phone("POST", "/tasks", {"title": "Bins"})
    assert (await seen())["nudge"] is False  # not turned on
    await phone("PUT", "/screen-time", {"on": True})
    assert (await seen())["nudge"] is True
    assert (await seen())["nudge"] is False  # not again so soon
    [reminder] = [r for r in await rows(Reminder) if r.kind == screentime.KIND]

    calls = fake_claude([text_message("The bins are lonely. Just find your shoes.\n[[REPLIES: On it | Later | Not today]]")]).calls
    sent = []

    async def deliver(text, kind, options):
        sent.append((text, kind, options))
        return True

    assert await scheduler.process_reminder(reminder.id, deliver) == "sent"
    assert sent == [("The bins are lonely. Just find your shoes.", "scrolling", ["On it", "Later", "Not today"])]
    assert "about 41 minutes of scrolling" in calls[0]["messages"][-1]["content"]
    assert not [r for r in await rows(Reminder) if r.kind == "followup"]  # one nudge, no chasing

    later = utcnow()
    for n in (2, 3, 4):
        later += timedelta(hours=2, minutes=1)
        monkeypatch.setattr(screentime, "utcnow", lambda now=later: now)
        monkeypatch.setattr(screentime, "local_now", lambda tz: datetime(2026, 12, 14, 12))
        async with dbmod.session() as db:
            data = json.loads(await dbmod.kv_get(db, screentime.NUDGED))
            await dbmod.kv_set(db, screentime.NUDGED, json.dumps({**data, "day": "2026-12-14"}))
            await db.commit()
        assert (await seen())["nudge"] is (n <= screentime.PER_DAY)


@pytest.mark.parametrize("why", ["empty list", "paused", "evening", "quiet hours", "turned off"])
async def test_scrolling_is_left_alone(phone, with_chat, why):  # noqa: F811
    await _all_day()
    await phone("PUT", "/screen-time", {"on": why != "turned off"})
    if why != "empty list":
        await phone("POST", "/tasks", {"title": "Bins"})
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        settings.paused = why == "paused"
        if why == "evening":
            settings.checkin_window_start = settings.checkin_window_end = "99:99"
        if why == "quiet hours":
            settings.quiet_start, settings.quiet_end = "00:00", "23:59"
        await db.commit()
    assert (await phone("POST", "/screen-time/noticed", {"minutes": 40}))["nudge"] is False


async def test_a_late_scrolling_nudge_is_dropped(phone, with_chat):  # noqa: F811
    async with dbmod.session() as db:
        db.add(Reminder(kind=screentime.KIND, due_at=utcnow() - timedelta(minutes=11), text="40", follow_up=False))
        await db.commit()
    assert await scheduler.process_reminder((await rows(Reminder))[-1].id, None) == "too late for scrolling"


async def test_a_shared_picture_is_seen_once_and_not_kept(phone, with_chat, fake_claude):  # noqa: F811
    calls = fake_claude([text_message("On the list: pay the bill."), text_message("Hello.")]).calls
    body = {"text": "Shared a picture.", "client_id": "share-0001", "picture": JPEG}
    assert (await phone("POST", "/messages", body))["text"] == "On the list: pay the bill."
    picture, words = calls[0]["messages"][-2]["content"]
    assert picture["source"] == {"type": "base64", "media_type": "image/jpeg", "data": JPEG} and words["text"] == "Shared a picture."
    await phone("POST", "/messages", {"text": "hi", "client_id": "share-0002"})
    assert JPEG not in str(calls[1]["messages"])
    async with dbmod.session() as db:
        assert JPEG not in str([m.text for m in (await db.execute(select(RecentMessage))).scalars()])
    for bad in ("####", base64.b64encode(b"<svg/>").decode()):
        await phone("POST", "/messages", {"text": "x", "client_id": "share-0003", "picture": bad}, status=422)


# ---------------------------------------------------------------- repeating appointments


@pytest.mark.parametrize("start, options, rule", [
    ("2026-12-22T10:00", {"repeat": "weekly"}, "FREQ=WEEKLY;BYDAY=TU"),
    ("2026-12-22T10:00", {"repeat": "weekly", "every": 2}, "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU"),
    ("2026-12-21T10:00", {"repeat": "weekly", "days": ["TH", "MO"]}, "FREQ=WEEKLY;BYDAY=MO,TH"),
    ("2026-12-21T10:00", {"repeat": "weekdays"}, "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"),
    ("2026-12-21T10:00", {"repeat": "daily", "times": 10}, "FREQ=DAILY;COUNT=10"),
    ("2026-12-15T10:00", {"repeat": "monthly"}, "FREQ=MONTHLY;BYMONTHDAY=15"),
    ("2027-01-31T10:00", {"repeat": "monthly"}, "FREQ=MONTHLY;BYMONTHDAY=28,29,30,31;BYSETPOS=-1"),
    ("2027-01-12T10:00", {"repeat": "monthly", "same_weekday": True}, "FREQ=MONTHLY;BYDAY=2TU"),
    ("2027-01-29T10:00", {"repeat": "monthly", "same_weekday": True}, "FREQ=MONTHLY;BYDAY=-1FR"),
    ("2027-03-03T10:00", {"repeat": "yearly"}, "FREQ=YEARLY"),
    # the last day counts in full, in their own time zone, in winter and in summer
    ("2026-12-22T10:00", {"repeat": "weekly", "until": "2027-01-26"}, "FREQ=WEEKLY;BYDAY=TU;UNTIL=20270126T225959Z"),
    ("2026-12-22T10:00", {"repeat": "weekly", "until": "2027-06-29"}, "FREQ=WEEKLY;BYDAY=TU;UNTIL=20270629T215959Z"),
    # just after midnight it is still the day before in UTC
    ("2026-12-22T00:30", {"repeat": "weekly"}, "FREQ=WEEKLY;BYDAY=TU"),
    ("2026-12-22T10:00", {"repeat": "none"}, None),
    ("2026-12-22T10:00", {}, None),
])
async def test_repeating_appointments(with_chat, google, monkeypatch, start, options, rule):  # noqa: F811
    text, err, body = await _add_event(monkeypatch, start, options)
    assert not err and "Added 'Physio'" in text
    assert body.get("recurrence") == (["RRULE:" + rule] if rule else None)
    assert body["start"]["timeZone"] == "Europe/Berlin" and body["start"]["dateTime"].startswith(start)


@pytest.mark.parametrize("options", [
    {"repeat": "hourly"},
    {"repeat": "weekly", "days": ["MO"]},  # the start is a Tuesday
    {"repeat": "weekly", "days": ["TU", "XX"]},
    {"repeat": "daily", "days": ["TU"]},
    {"repeat": "weekly", "same_weekday": True},
    {"repeat": "weekly", "until": "2026-12-01"},
    {"repeat": "weekly", "until": "2027-12-01", "times": 5},
    {"repeat": "weekly", "until": "soon"},
    {"repeat": "weekly", "every": 100},
    {"repeat": "weekly", "times": 100000},
    {"every": 2},
])
async def test_a_pattern_that_makes_no_sense_adds_nothing(with_chat, google, monkeypatch, options):  # noqa: F811
    text, err, body = await _add_event(monkeypatch, "2026-12-22T10:00", options)
    assert err and body is None, text


async def _add_event(monkeypatch, start, options):
    sent = []

    class Service:
        def events(self): return self
        def insert(self, calendarId, body):
            sent.append(body)
            return self
        def execute(self): return {"htmlLink": "https://calendar.example/1"}

    async def credentials(db): return None

    monkeypatch.setattr(gcal, "_service", lambda creds: Service())
    monkeypatch.setattr(gcal, "_credentials", credentials)
    async with dbmod.session() as db:
        ctx = ToolContext(db=db, settings=await dbmod.get_settings(db))
        end = start[:11] + f"{int(start[11:13]) + 1:02d}" + start[13:]
        text, err = await run_tool(ctx, "create_calendar_block", {"title": "Physio", "start": start, "end": end, "user_confirmed": True, **options})
    return text, err, sent[0] if sent else None


def test_a_repeating_event_is_marked():
    event = {"summary": "Physio", "start": {"dateTime": "2026-12-22T10:00:00+01:00"}, "end": {"dateTime": "2026-12-22T11:00:00+01:00"}}
    assert gcal.format_event(event, "Europe/Berlin").endswith(": Physio")
    assert gcal.format_event(event | {"recurringEventId": "x"}, "Europe/Berlin").endswith(": Physio (repeats)")
