from datetime import timedelta

import pytest
from sqlalchemy import select

from app import db as dbmod
from app import places, scheduler, tasks, tenant
from app.coach import context
from app.models import Account, Commitment, Habit, HabitLapse, HabitLog, Place, Reminder, Settings, Task
from app.timeutil import local_today, utcnow
from tests.conftest import text_message
from tests.test_coach import _tool
from tests.test_mobile import _connect, client  # noqa: F401

TZ = "Europe/Berlin"


@pytest.fixture
async def phone(client):  # noqa: F811
    auth = await _connect(client)

    async def call(method, path, body=None, status=200):
        response = await client.request(method, "/api" + path, headers=auth, json=body)
        assert response.status_code == status, response.text
        return response.json()

    async with dbmod.session() as db:
        await dbmod.kv_set(db, "nightly_date", "x")
        settings = await dbmod.get_settings(db)
        settings.quiet_start = settings.quiet_end = "00:00"
        await db.commit()
    return call


async def rows(model):
    async with dbmod.session() as db:
        return list((await db.execute(select(model).order_by(model.id))).scalars())


def titles(data, done=False):
    return [t["title"] for t in data["tasks"] if t["done"] is done]


async def test_checked_tasks_sink_and_undo_puts_them_back(phone):
    for title in ("call the dentist", "Laundry", "Bins"):
        data = await phone("POST", "/tasks", {"title": title})
    assert titles(data) == ["Call the dentist", "Laundry", "Bins"]
    first, laundry, bins = (t["id"] for t in data["tasks"])
    data = await phone("POST", f"/tasks/{first}", {"action": "done"})
    assert [(t["title"], t["done"]) for t in data["tasks"]] == [("Laundry", False), ("Bins", False), ("Call the dentist", True)]
    assert titles(await phone("POST", f"/tasks/{first}", {"action": "undo"})) == ["Call the dentist", "Laundry", "Bins"]
    assert titles(await phone("POST", f"/tasks/{bins}", {"action": "first"})) == ["Bins", "Call the dentist", "Laundry"]
    assert titles(await phone("POST", f"/tasks/{laundry}", {"action": "rename", "title": "Hang up the laundry"}))[2] == "Hang up the laundry"
    assert titles(await phone("POST", f"/tasks/{bins}", {"action": "remove"})) == ["Call the dentist", "Hang up the laundry"]
    assert titles(await phone("POST", f"/tasks/{bins}", {"action": "undo"}))[0] == "Bins"
    await phone("POST", "/tasks", {"title": "   "}, status=422)
    await phone("POST", "/tasks/999", {"action": "done"}, status=404)


async def test_the_widget_gets_the_same_tasks_without_asking_google(phone, monkeypatch):
    async def google(*args):
        raise AssertionError("the widget has no use for appointments")
    await phone("POST", "/tasks", {"title": "Fold one shirt"})
    everything = (await phone("GET", "/today"))["tasks"]
    monkeypatch.setattr("app.mobile_api.gcal.list_events", google)
    assert everything and await phone("GET", "/tasks") == {"tasks": everything}


async def test_open_tasks_carry_over_and_checked_ones_do_not(phone):
    data = await phone("POST", "/tasks", {"title": "Open one"})
    data = await phone("POST", "/tasks", {"title": "Done one"})
    await phone("POST", f"/tasks/{data['tasks'][1]['id']}", {"action": "done"})
    async with dbmod.session() as db:
        todo, done, _ = await tasks.lists(db, TZ, utcnow() + timedelta(days=1))
    assert [t.title for t in todo] == ["Open one"] and done == []


async def test_not_today_hides_it_and_moves_its_nudge(phone):
    data = await phone("POST", "/tasks", {"title": "Reply to Sam"})
    task_id = data["tasks"][0]["id"]
    soon = utcnow() + timedelta(seconds=5)
    async with dbmod.session() as db:
        db.add(Reminder(kind="reminder", due_at=soon, text="Sam", task_id=task_id))
        await db.commit()
    assert (await phone("POST", f"/tasks/{task_id}", {"action": "tomorrow"}))["tasks"] == []
    async with dbmod.session() as db:
        todo, _, waiting = await tasks.lists(db, TZ)
        assert todo == [] and len(waiting) == 1
        todo, _, _ = await tasks.lists(db, TZ, tasks.day_start(local_today(TZ) + timedelta(days=1), TZ))
        assert [t.title for t in todo] == ["Reply to Sam"]
    reminder = (await rows(Reminder))[0]
    assert reminder.status == "pending" and timedelta(hours=22) < reminder.due_at - soon < timedelta(hours=26)


async def test_checking_off_stops_the_nudges_and_undo_brings_them_back(phone):
    _, err = await _tool("create_habit", {"name": "Walk", "times_per_week": 7})
    assert not err
    due = (utcnow() + timedelta(hours=5)).isoformat() + "Z"
    text, err = await _tool("create_commitment", {"plan": "At five I walk", "title": "Evening walk", "first_step": "Shoes on", "due_at": due, "habit_id": 1})
    assert not err, text
    task = (await rows(Task))[0]
    if task.hidden_until:  # the test runs late in the evening, so "in five hours" is tomorrow
        await phone("POST", f"/tasks/{task.id}", {"action": "first"})
    async with dbmod.session() as db:  # one that was sent already, with a follow-up on its way
        sent = Reminder(kind="reminder", due_at=utcnow(), text="walk", status="sent", task_id=task.id)
        db.add(sent)
        await db.flush()
        db.add(Reminder(kind="followup", due_at=utcnow() + timedelta(hours=1), chain_id=sent.id, followup_index=1))
        await db.commit()
    shown = (await phone("GET", "/today"))["tasks"]
    assert [(t["title"], t["detail"]) for t in shown] == [("Evening walk", "Shoes on")]

    await phone("POST", f"/tasks/{task.id}", {"action": "done"})
    assert "pending" not in [r.status for r in await rows(Reminder)]
    assert (await rows(Commitment))[0].outcome == "done" and len(await rows(HabitLog)) == 1
    # the coach hears about it later and records it too: that doesn't count the habit twice
    await _tool("record_outcome", {"commitment_id": 1, "outcome": "done"})
    assert len(await rows(HabitLog)) == 1

    await phone("POST", f"/tasks/{task.id}", {"action": "undo"})
    assert [r.status for r in await rows(Reminder)] == ["pending", "pending", "sent", "pending"]
    assert await rows(HabitLog) == [] and (await rows(Habit))[0].last_done_at is None


async def test_coach_outcomes_and_the_list_agree(phone):
    due = (utcnow() + timedelta(minutes=1)).isoformat() + "Z"
    await _tool("create_commitment", {"plan": "Now I call", "title": "Call", "due_at": due})
    text, _ = await _tool("record_outcome", {"commitment_id": 1, "outcome": "not_done", "obstacle": "tired"})
    assert "stays on the list" in text and (await rows(Task))[0].status == "open"
    assert {r.status for r in await rows(Reminder)} == {"cancelled"}
    await _tool("create_commitment", {"plan": "Later I call", "task_id": 1, "due_at": due})
    assert len(await rows(Task)) == 1
    await _tool("record_outcome", {"commitment_id": 2, "outcome": "done"})
    assert (await rows(Task))[0].status == "done"
    _, err = await _tool("set_reminder", {"text": "call", "due_at": due, "task_id": 1})
    assert err


async def test_undo_opens_a_lapse_again(phone):
    now = utcnow()
    async with dbmod.session() as db:
        habit = Habit(name="Walk", state="lapsed", last_done_at=now - timedelta(days=9))
        db.add(habit)
        await db.flush()
        db.add_all([HabitLapse(habit_id=habit.id, started_at=now - timedelta(days=8)), HabitLog(habit_id=habit.id, done_at=now - timedelta(days=9))])
        task = await tasks.add(db, "Walk")
        db.add(Commitment(plan="walk", due_at=now, habit_id=habit.id, task_id=task.id))
        await db.commit()
    await phone("POST", "/tasks/1", {"action": "done"})
    assert (await rows(Habit))[0].state == "active"
    await phone("POST", "/tasks/1", {"action": "undo"})
    habit = (await rows(Habit))[0]
    assert habit.state == "lapsed" and habit.last_done_at == now - timedelta(days=9) and (await rows(HabitLapse))[0].ended_at is None


async def test_coach_adds_without_doubles_and_sees_the_list(phone):
    text, err = await _tool("add_task", {"title": "Buy cat litter", "first_step": "Check the size"})
    assert not err and "#1" in text
    _, err = await _tool("add_task", {"title": "buy cat litter"})
    assert err
    day = (local_today(TZ) + timedelta(days=3)).isoformat()
    await _tool("add_task", {"title": "Renew passport", "not_before": day})
    await _tool("add_task", {"title": "Call mum", "start_with_this": True})
    await phone("POST", "/tasks/1", {"action": "done"})
    async with dbmod.session() as db:
        _, live = await context.build_context(db, await dbmod.get_settings(db))
        brief = await scheduler.brief_material(db, await dbmod.get_settings(db), utcnow())
    assert "first one first:\n#3 Call mum" in live and "Checked off today: #1 Buy cat litter" in live
    assert f"#2 Renew passport | from" in live and "task #3 Call mum" in brief and "passport" not in brief


async def test_make_it_smaller(phone, fake_claude):
    await phone("POST", "/tasks", {"title": "Taxes"})
    calls = fake_claude([text_message('"Put the letter on the table"\n'), text_message("Find the letter")])
    assert (await phone("POST", "/tasks/1", {"action": "smaller"}))["tasks"][0]["detail"] == "Put the letter on the table"
    await phone("POST", "/tasks/1", {"action": "smaller"})
    assert "too big: Put the letter on the table" in str(calls.calls[1]["messages"])

    def broken(kwargs):
        raise RuntimeError("down")

    fake_claude([broken])
    await phone("POST", "/tasks/1", {"action": "smaller"}, status=502)
    assert (await rows(Task))[0].first_step == "Find the letter"


@pytest.mark.no_user
async def test_older_commitments_move_to_the_list_once(database):
    async with dbmod.system_session() as db:
        db.add_all([Account(id=2), Settings(user_id=2, timezone=TZ)])
        for user in (1, 2):
            db.add(Commitment(user_id=user, plan=f"plan of {user}", due_at=utcnow() - timedelta(days=1)))
            db.add(Commitment(user_id=user, plan="old", due_at=utcnow(), outcome="done"))
        await db.flush()
        db.add(Reminder(user_id=2, kind="commitment", due_at=utcnow(), commitment_id=3))
        await db.commit()
    assert await tasks.adopt_commitments() == 2 and await tasks.adopt_commitments() == 0
    with tenant.as_user(2):
        assert [t.title for t in await rows(Task)] == ["plan of 2"]
        assert (await rows(Reminder))[0].task_id == (await rows(Task))[0].id


# ------------------------------------------------------------------ places


async def _place(phone, name="the gym", kind="visit", **more):
    await phone("GET", "/places")
    text, err = await _tool("save_place", {"name": name, "kind": kind, **more})
    assert not err, text
    return (await phone("GET", "/places"))["places"][-1]["id"]


async def _event(phone, place_id, event, ago):
    at = (utcnow() - timedelta(minutes=ago)).isoformat() + "Z"
    await phone("POST", f"/places/{place_id}/event", {"event": event, "at": at})


async def _tick():
    sent = []

    async def deliver(text, kind, options=()):
        sent.append((kind, text))
        return True

    return await scheduler.tick(deliver), sent


async def test_places_need_the_new_app(phone):
    _, err = await _tool("save_place", {"name": "Gym", "kind": "visit"})
    assert err and await rows(Place) == []
    place_id = await _place(phone)
    assert (await phone("PUT", f"/places/{place_id}"))["places"][0]["ready"] is True
    assert await _place(phone, "Gym") == place_id  # the same one, at a new spot
    assert (await phone("GET", "/places"))["places"][0]["ready"] is False
    assert (await phone("DELETE", f"/places/{place_id}"))["places"] == []
    await phone("POST", f"/places/{place_id}/event", {"event": "arrived", "at": utcnow().isoformat() + "Z"}, status=404)


async def test_gym_is_checked_off_after_a_while_without_a_message(phone):
    await _tool("create_habit", {"name": "Gym", "times_per_week": 3})
    place_id = await _place(phone, habit_id=1)
    await phone("POST", "/tasks", {"title": "Pack the gym bag"})
    await phone("POST", "/tasks", {"title": "Go to the gym"})
    await _event(phone, place_id, "arrived", 5)
    assert await _tick() == ([], [])
    async with dbmod.session() as db:  # fifteen minutes later
        (await db.execute(select(Reminder).where(Reminder.kind == "visit"))).scalar_one().due_at = utcnow()
        (await dbmod.get_settings(db)).paused = True
        await db.commit()
    assert await _tick() == (["visit checked off"], [])
    data = await phone("GET", "/today")
    assert titles(data) == ["Pack the gym bag"] and data["tasks"][1] == {"id": 2, "title": "Go to the gym", "detail": places.NOTICED, "done": True}
    assert len(await rows(HabitLog)) == 1
    await _event(phone, place_id, "left", 0)
    assert len(await rows(HabitLog)) == 1
    await phone("POST", "/tasks/2", {"action": "undo"})
    assert await rows(HabitLog) == [] and titles(await phone("GET", "/today")) == ["Pack the gym bag", "Go to the gym"]


async def test_walking_past_the_gym_counts_for_nothing(phone):
    place_id = await _place(phone)
    await _event(phone, place_id, "left", 30)  # phones report this when they start watching
    await _event(phone, place_id, "arrived", 12)
    await _event(phone, place_id, "left", 4)
    assert (await rows(Reminder))[0].status == "cancelled" and await rows(Task) == []


async def test_visit_without_signal_is_counted_afterwards_and_undo_removes_it(phone):
    place_id = await _place(phone)
    await _event(phone, place_id, "arrived", 90)
    await _event(phone, place_id, "arrived", 60)  # reported again after a restart
    await _event(phone, place_id, "left", 10)
    data = await phone("GET", "/today")
    assert titles(data, done=True) == ["Gym"] and [r.status for r in await rows(Reminder)] == ["cancelled"]
    assert (await phone("POST", "/tasks/1", {"action": "undo"}))["tasks"] == []
    assert titles(await phone("GET", "/today")) == []


async def test_shop_message_only_when_there_is_something_to_buy(phone, fake_claude):
    place_id = await _place(phone, "Lidl", "shop")
    calls = fake_claude([text_message("Cat litter. That's the whole mission.\n[[REPLIES: Done | Not yet | Later]]")])
    await _event(phone, place_id, "arrived", 1)
    assert await rows(Reminder) == []  # the list is empty
    await _event(phone, place_id, "left", 0)
    await phone("POST", "/tasks", {"title": "Buy cat litter"})
    await _event(phone, place_id, "arrived", 0)
    assert await _tick() == (["sent"], [("place", "Cat litter. That's the whole mission.")])
    assert "arrived at the shop 'Lidl'" in str(calls.calls[0]) and "Buy cat litter" in str(calls.calls[0])
    await _event(phone, place_id, "left", 0)
    await _event(phone, place_id, "arrived", 0)  # back for a forgotten bag
    assert (await _tick())[1] == [] and len(calls.calls) == 1
    assert "followup" not in [r.kind for r in await rows(Reminder)]


async def test_shop_message_is_dropped_when_it_no_longer_helps(phone):
    place_id = await _place(phone, "Lidl", "shop")
    await phone("POST", "/tasks", {"title": "Buy cat litter"})
    await _event(phone, place_id, "arrived", 30)  # the phone only got through now
    assert await rows(Reminder) == []
    await _event(phone, place_id, "left", 5)
    await _event(phone, place_id, "arrived", 4)
    await _event(phone, place_id, "left", 1)  # gone before it was sent
    assert [r.status for r in await rows(Reminder)] == ["cancelled"]


@pytest.mark.parametrize("title, yes", [("Gym", True), ("go to the gym", True), ("My gym session", True), ("Pack gym bag", False), ("Cancel the gym", False), ("Gymnastics", False)])
def test_which_tasks_a_visit_completes(title, yes):
    assert places._is_going_there(title, "Gym") is yes and places._is_going_there(title, "the gym") is yes


def test_export_and_forget_cover_every_kind_of_personal_data():
    from app import accounts, handlers

    kept = {"settings", "kv", "usage_daily", "calendar_auth", "app_devices"}  # handled on their own, or not about the person
    assert {m.__tablename__ for m in handlers.USER_DATA_TABLES} == {m.__tablename__ for m in accounts.personal_tables()} - kept
