import asyncio
import re
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app import db as dbmod
from app import delivery, handlers, mobile_api, push, replies, scheduler, telegram_api
from app.main import app
from app.models import AppDevice, Commitment, Goal, Habit, HabitLapse, RecentMessage, Reminder, Step
from app.timeutil import utcnow
from tests.conftest import text_message


@pytest.fixture
async def client(with_chat):
    mobile_api._turns.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _connect(client) -> dict:
    code = await mobile_api.new_pairing_code()
    response = await client.post("/api/pair", json={"code": code.lower(), "name": "Pixel", "platform": "android"})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["token"]}


async def test_everything_needs_a_connected_phone(client):
    for method, path in [("GET", "/api/messages"), ("POST", "/api/messages"), ("GET", "/api/tracking"), ("PUT", "/api/push-token"), ("DELETE", "/api/device")]:
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "nope"}):
            assert (await client.request(method, path, headers=headers, json={})).status_code == 401, path


async def test_code_works_once_and_has_no_time_limit(client, monkeypatch):
    code = await mobile_api.new_pairing_code()
    assert (await client.post("/api/pair", json={"code": code})).status_code == 200
    assert (await client.post("/api/pair", json={"code": code})).status_code == 403
    code = await mobile_api.new_pairing_code()
    later = utcnow() + timedelta(days=30)
    monkeypatch.setattr(mobile_api, "utcnow", lambda: later)
    assert (await client.post("/api/pair", json={"code": code})).status_code == 200


async def test_new_code_replaces_the_old_one(client):
    old = await mobile_api.new_pairing_code()
    new = await mobile_api.new_pairing_code()
    assert (await client.post("/api/pair", json={"code": old})).status_code == 403
    assert (await client.post("/api/pair", json={"code": new})).status_code == 200


async def test_code_stops_working_after_wrong_tries(client):
    code = await mobile_api.new_pairing_code()
    for _ in range(mobile_api.CODE_TRIES):
        assert (await client.post("/api/pair", json={"code": "WRONGONE"})).status_code == 403
    assert (await client.post("/api/pair", json={"code": code})).status_code == 403


async def test_key_is_stored_as_a_hash_and_can_be_revoked(client):
    auth = await _connect(client)
    async with dbmod.session() as db:
        device = (await db.execute(select(AppDevice))).scalars().one()
        assert device.token_hash not in auth["Authorization"] and len(device.token_hash) == 64
    assert (await client.get("/api/messages", headers=auth)).status_code == 200
    assert await mobile_api.disconnect_all() == 1
    assert (await client.get("/api/messages", headers=auth)).status_code == 401


async def test_chat_is_shared_and_repeats_are_answered_once(client, fake_claude):
    auth = await _connect(client)
    calls = fake_claude([text_message("Dentist first."), text_message("second")])
    body = {"text": "laundry is in", "client_id": "abcdefgh", "spoken": True}
    one, two = await asyncio.gather(*(client.post("/api/messages", json=body, headers=auth) for _ in range(2)))
    assert one.json() == two.json() == {"text": "Dentist first.", "replies": []}
    assert len(calls.calls) == 1
    listed = (await client.get("/api/messages", headers=auth)).json()["messages"]
    assert [(m["role"], m["text"]) for m in listed] == [("user", "laundry is in"), ("assistant", "Dentist first.")]
    assert (await client.get(f"/api/messages?after={listed[-1]['id']}", headers=auth)).json() == {"messages": []}
    assert (await client.post("/api/messages", json={**body, "text": "   ", "client_id": "zzzzzzzz"}, headers=auth)).status_code == 422


async def test_failed_answer_can_be_tried_again(client, fake_claude):
    auth = await _connect(client)

    def broken(kwargs):
        raise RuntimeError("boom")

    fake_claude([broken, text_message("Here now.")])
    body = {"text": "hi", "client_id": "abcdefgh"}
    assert (await client.post("/api/messages", json=body, headers=auth)).status_code == 502
    assert (await client.post("/api/messages", json=body, headers=auth)).json()["text"] == "Here now."


async def test_tracking_hides_reminder_text_and_times(client):
    auth = await _connect(client)
    now = utcnow()
    async with dbmod.session() as db:
        goal = Goal(title="Taxes")
        habit = Habit(name="Evening walk", cue="after dinner")
        db.add_all([goal, habit, Commitment(plan="Call the dentist", due_at=now)])
        await db.flush()
        db.add(Step(goal_id=goal.id, text="find the letter"))
        db.add(HabitLapse(habit_id=habit.id, started_at=now - timedelta(days=30), ended_at=now - timedelta(days=24)))
        db.add(HabitLapse(habit_id=habit.id, started_at=now - timedelta(days=3), ended_at=now - timedelta(days=1)))
        db.add(Reminder(kind="reminder", due_at=now, text="Laundry went in 14:10. Ask if it's hung up."))
        await db.commit()
    data = (await client.get("/api/tracking", headers=auth)).json()
    assert {"kind": "task", "title": "Call the dentist", "detail": "Today"} in data["today"]
    assert {"kind": "reminder", "title": "1 reminder", "detail": "I'll bring it up later"} in data["today"]
    assert "Laundry" not in str(data)
    assert data["goals"] == [{"title": "Taxes", "detail": "Next: find the letter"}]
    assert data["habits"][0]["detail"] == "Back after 2 days. Last time it took 6."


async def test_proactive_messages_reach_the_phone_even_if_telegram_is_down(client, monkeypatch):
    auth = await _connect(client)
    await client.put("/api/push-token", json={"push_token": "device-token"}, headers=auth)
    pushed = []

    async def fake_push(text, kind, options=None):
        pushed.append((text, kind))
        return 1

    async def down(*a, **k):
        raise RuntimeError("Telegram is down")

    monkeypatch.setattr(push, "send", fake_push)
    monkeypatch.setattr(telegram_api, "send_message", down)
    assert await delivery.deliver_proactive("Hung up yet?", "reminder") is True
    assert pushed == [("Hung up yet?", "reminder")]


def test_notification_buttons_follow_the_message():
    def buttons(options):
        data = push.build_message("t", "Hung up yet?", "reminder", options)["message"]["data"]
        assert data["message"] == "Hung up yet?"
        return data.get("categoryId")

    assert buttons(["Done", "Not yet", "Later"]) == "nudge" and buttons(["Good", "So-so", "Rough"]) == "mood"
    assert buttons(["The dishes", "The email"]) is None and buttons([]) is None and buttons(None) is None


def test_phone_prompt_and_server_know_the_same_buttons():
    root = Path(__file__).parent.parent
    phone = (root / "mobile/src/notifications.ts").read_text(encoding="utf-8")
    block = re.search(r"const sets[^{]*{(.*?)\n};", phone, re.DOTALL).group(1)
    found = {name: tuple(re.findall(r"'([^']+)'", words)) for name, words in re.findall(r"'?([\w-]+)'?: \[(.*?)\]", block)}
    assert found == replies.NOTIFICATION_SETS
    prompt = (root / "app/coach/prompt.md").read_text(encoding="utf-8")
    assert set(re.findall(r"^  - (.+ \| .+)$", prompt, re.MULTILINE)) == {" | ".join(words) for words in found.values()}


@pytest.mark.parametrize("raw, text, options", [
    ("Hung up?\n[[REPLIES: Done | Not yet | Later]]", "Hung up?", ["Done", "Not yet", "Later"]),
    ("Which?\n\n[[replies:  The dishes |The   email ]]  ", "Which?", ["The dishes", "The email"]),
    ("Go.", "Go.", []),
    ("One?\n[[REPLIES: Yes]]", "One?", []),
    ("Four?\n[[REPLIES: a | b | c | d]]", "Four?", []),
    ("Same?\n[[REPLIES: Yes | yes | No]]", "Same?", ["Yes", "No"]),
    ("Long?\n[[REPLIES: Yes | No | " + "x" * 40 + "]]", "Long?", ["Yes", "No"]),
    ("Broken?\n[[REPLIES: Yes | No", "Broken?", []),
    ("[[REPLIES: Yes | No]]", "", ["Yes", "No"]),
])
def test_reply_line_is_cut_off(raw, text, options):
    assert replies.split(raw) == (text, options)


async def test_replies_travel_with_the_message(client, fake_claude):
    auth = await _connect(client)
    calls = fake_claude([text_message("Is it hung up?\n[[REPLIES: Done | Not yet | Later]]"), text_message("Lovely.")])
    body = {"text": "laundry is in", "client_id": "abcdefgh"}
    assert (await client.post("/api/messages", json=body, headers=auth)).json() == {"text": "Is it hung up?", "replies": ["Done", "Not yet", "Later"]}
    listed = (await client.get("/api/messages", headers=auth)).json()["messages"]
    assert listed[-1]["text"] == "Is it hung up?" and listed[-1]["replies"] == ["Done", "Not yet", "Later"] and listed[0]["replies"] == []
    await client.post("/api/messages", json={"text": "Done", "client_id": "abcdefgi"}, headers=auth)
    # he sees which buttons he offered, so he knows what "Done" answers
    assert "Is it hung up?\n[[REPLIES: Done | Not yet | Later]]" in str([m["content"] for m in calls.calls[1]["messages"]][1])


async def test_telegram_never_shows_the_reply_line(client, fake_claude, monkeypatch):
    sent = []

    async def call(method, **params):
        sent.append(params.get("text", ""))
        return {}

    monkeypatch.setattr(telegram_api, "call", call)
    fake_claude([text_message("Hung up?\n[[REPLIES: Done | Not yet | Later]]")] * 2)
    async with dbmod.session() as db:
        db.add(Reminder(kind="reminder", due_at=utcnow(), text="laundry"))
        await dbmod.kv_set(db, "nightly_date", "x")
        (await dbmod.get_settings(db)).quiet_end = "00:00"
        await db.commit()
        reminder_id = (await db.execute(select(Reminder.id))).scalar_one()
    assert await scheduler.process_reminder(reminder_id, delivery.deliver_proactive) == "sent"
    await handlers._handle_message(1001, {"text": "hi"})
    assert sent.count("Hung up?") == 2 and "REPLIES" not in str(sent)


async def test_push_is_off_without_firebase(client):
    assert push.enabled() is False and await push.send("hi", "reminder") == 0
