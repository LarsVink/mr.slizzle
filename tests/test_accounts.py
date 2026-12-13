"""Several people on one server: nobody sees, changes or triggers anything of somebody else's."""

import asyncio
import re
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import delete, event, func, select, update

from app import accounts, delivery, gcal, handlers, limits, mobile_api, push, scheduler, telegram_api, tenant
from app import db as dbmod
from app.coach import context, engine, memory_store
from app.coach.tools import ToolContext, run_tool
from app.config import config
from app.main import app
from app.models import Account, AppDevice, Base, Checkin, Commitment, Goal, GuestSpend, Habit, MemoryNote, Owned, RecentMessage, Reminder, Settings, Step, Summary, UsageDaily
from app.timeutil import utcnow
from tests.conftest import text_message, tool_message

pytestmark = pytest.mark.no_user

OWNED = {m.local_table.name for m in Base.registry.mappers if issubclass(m.class_, Owned)}


class OwnTask(httpx.ASGITransport):
    """Like the real server: every request runs in a task of its own."""

    async def handle_async_request(self, request):
        return await asyncio.create_task(super().handle_async_request(request))


@pytest.fixture
async def client(database, monkeypatch):
    mobile_api._turns.clear()

    async def verify(id_token):
        """Stands in for Firebase: the token "ann" is Ann's."""
        if id_token == "bad":
            raise accounts.SignInError("That sign-in didn't work. Try again.")
        return {"sub": f"uid-{id_token}", "email": f"{id_token}@example.com", "email_verified": True}

    deleted = []

    async def delete_login(uid):
        deleted.append(uid)

    monkeypatch.setattr(accounts, "verify", verify)
    monkeypatch.setattr(accounts, "_delete_firebase_user", delete_login)
    async with httpx.AsyncClient(transport=OwnTask(app=app), base_url="http://test") as c:
        c.deleted_logins = deleted
        yield c


async def _sign_in(client, who: str) -> dict:
    response = await client.post("/api/session", json={"id_token": who, "timezone": "Europe/Luxembourg", "platform": "android"})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["token"]}


async def _user_id(who: str) -> int:
    async with dbmod.system_session() as db:
        return (await db.execute(select(Account.id).where(Account.firebase_uid == f"uid-{who}"))).scalar_one()


async def _fill(word: str) -> None:
    """One of everything for the current user, each containing the word."""
    now = utcnow()
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        settings.crisis_contacts = f"{word} crisis line"
        goal, habit = Goal(title=f"{word} goal"), Habit(name=f"{word} habit", created_at=now - timedelta(days=60))
        db.add_all([goal, habit])
        await db.flush()
        db.add_all([
            Step(goal_id=goal.id, text=f"{word} step"), Commitment(plan=f"{word} plan", due_at=now),
            Reminder(kind="reminder", due_at=now, text=f"{word} reminder"), Checkin(kind="checkin"),
            MemoryNote(path="/memories/profile.md", content=f"{word} note"), Summary(kind="daily", period_start=now.date(), text=f"{word} summary"),
        ])
        await engine.add_message(db, "user", f"{word} message")
        await dbmod.kv_set(db, "weather_place", f"{word}ville|1|2")
        await db.commit()


# ------------------------------------------------------------------ the separation itself


async def test_nothing_works_without_a_user(database):
    async with dbmod.session() as db:
        for model in (Goal, Settings, AppDevice, MemoryNote):
            with pytest.raises(tenant.NoUser):
                await db.execute(select(model))
        with pytest.raises(tenant.NoUser):
            await db.execute(select(Goal.id).limit(1))
        with pytest.raises(tenant.NoUser):
            await db.execute(update(Reminder).values(status="sent"))
        with pytest.raises(tenant.NoUser):
            await db.execute(delete(Goal))
        with pytest.raises(tenant.NoUser):
            await dbmod.get_settings(db)
        db.add(Goal(title="whose?"))
        with pytest.raises(tenant.NoUser):
            await db.flush()


async def test_every_kind_of_query_stays_with_its_user(client):
    await _sign_in(client, "ann")
    await _sign_in(client, "bob")
    ann, bob = await _user_id("ann"), await _user_id("bob")
    for user, word in ((ann, "apple"), (bob, "banana")):
        with tenant.as_user(user):
            await _fill(word)
    for _ in range(3):  # switching back and forth, so a remembered query can't hold on to the first user
        for user, word, other in ((ann, "apple", "banana"), (bob, "banana", "apple")):
            with tenant.as_user(user):
                async with dbmod.session() as db:
                    for model in accounts.personal_tables():
                        rows = (await db.execute(select(model))).scalars().all()
                        assert {r.user_id for r in rows} <= {user}, model
                        assert other not in str([handlers._row_to_dict(r) for r in rows])
                    assert (await db.execute(select(func.count()).select_from(Goal))).scalar() == 1
                    assert (await db.execute(select(func.count(Goal.id)))).scalar() == 1
                    assert (await db.execute(select(Goal.title))).scalars().all() == [f"{word} goal"]
                    joined = await db.execute(select(Step.text, Goal.title).join(Goal, Goal.id == Step.goal_id))
                    assert joined.all() == [(f"{word} step", f"{word} goal")]
                    assert await dbmod.kv_get(db, "weather_place") == f"{word}ville|1|2"
                    assert [n.content for n in await memory_store.all_notes(db)] == [f"{word} note"]
    async with dbmod.system_session() as db:
        theirs = (await db.execute(select(Goal.id).where(Goal.user_id == bob))).scalar_one()
    with tenant.as_user(ann):
        async with dbmod.session() as db:
            assert await db.get(Goal, theirs) is None
            assert (await db.execute(update(Goal).where(Goal.id == theirs).values(title="mine now"))).rowcount == 0
            assert (await db.execute(delete(Goal).where(Goal.id == theirs))).rowcount == 0
            await db.execute(delete(MemoryNote))
            await db.execute(update(Reminder).values(status="cancelled"))
            db.add(Goal(title="planted", user_id=bob))
            with pytest.raises(tenant.NoUser):
                await db.flush()
            await db.rollback()
            await db.execute(delete(MemoryNote))
            await db.execute(update(Reminder).values(status="cancelled"))
            await db.commit()
    with tenant.as_user(bob):
        async with dbmod.session() as db:
            assert len(await memory_store.all_notes(db)) == 1
            assert (await db.execute(select(Reminder.status))).scalars().all() == ["pending"]


async def test_the_coach_cannot_touch_someone_elses_things(client):
    await _sign_in(client, "ann")
    await _sign_in(client, "bob")
    with tenant.as_user(await _user_id("bob")):
        await _fill("banana")
    async with dbmod.system_session() as db:
        ids = {m: (await db.execute(select(m.id))).scalar_one() for m in (Goal, Step, Commitment, Habit, Reminder)}
    attempts = [
        ("update_goal", {"goal_id": ids[Goal], "title": "x"}), ("add_step", {"goal_id": ids[Goal], "text": "x"}),
        ("record_goal_checkback", {"goal_id": ids[Goal], "still_holding": True}), ("update_step", {"step_id": ids[Step], "text": "x"}),
        ("record_outcome", {"commitment_id": ids[Commitment], "outcome": "done"}), ("update_habit", {"habit_id": ids[Habit], "name": "x"}),
        ("log_habit", {"habit_id": ids[Habit]}), ("cancel_reminder", {"reminder_id": ids[Reminder]}),
        ("snooze_reminder", {"reminder_id": ids[Reminder], "minutes": 5}),
        ("create_commitment", {"plan": "x", "due_at": "2099-01-01T10:00", "goal_id": ids[Goal]}),
        ("get_calendar_connect_link", {}), ("memory", {"command": "view", "path": "/memories/profile.md"}),
    ]
    with tenant.as_user(await _user_id("ann")):
        async with dbmod.session() as db:
            ctx = ToolContext(db=db, settings=await dbmod.get_settings(db))
            for name, args in attempts:
                text, is_error = await run_tool(ctx, name, args)
                assert is_error and "banana" not in text, name
            for name, args in (("search_memory", {"query": "banana"}), ("list_goals", {}), ("list_habits", {}), ("list_reminders", {}), ("get_progress_stats", {})):
                assert "banana" not in (await run_tool(ctx, name, args))[0], name


async def test_every_request_to_the_database_names_the_user(client, fake_claude, monkeypatch):
    """Reads the actual SQL of a working day, so a query that slips past the separation shows up here."""
    auth = await _sign_in(client, "ann")
    with tenant.as_user(await _user_id("ann")):
        await _fill("apple")

    async def sent(text, kind, options=()):
        return 1

    monkeypatch.setattr(push, "send", sent)
    fake_claude([tool_message("create_goal", {"title": "g"}), *[text_message("ok")] * 12])
    seen = []

    @event.listens_for(dbmod.engine.sync_engine, "before_cursor_execute")
    def look(conn, cursor, statement, parameters, ctx, many):
        seen.append(statement)

    await client.put("/api/push-token", json={"push_token": "phone-a"}, headers=auth)
    await client.post("/api/messages", json={"text": "hello", "client_id": "abcdefgh"}, headers=auth)
    await client.get("/api/messages", headers=auth)
    await client.get("/api/tracking", headers=auth)
    with tenant.as_user(await _user_id("ann")):
        seen.clear()
        await scheduler.nightly((utcnow() + timedelta(days=1)).date(), utcnow() + timedelta(days=1))
        await engine.run_turn(user_text="hi")
        await handlers.export_data()
    bad = []
    for sql in seen:
        tables = set(re.findall(r"(?:FROM|UPDATE|JOIN) (\w+)", sql)) & OWNED
        # Saving a row that was loaded before goes by its id; that row was already this user's.
        saving = sql.startswith("UPDATE") and re.search(r"WHERE \w+\.id = \?$", sql)
        if tables and not saving and not re.search(r"(user_id|settings\.id|calendar_auth\.id) = ", sql):
            bad.append(sql)
    assert len(seen) > 30 and not bad, bad


# ------------------------------------------------------------------ through the app


async def test_signing_up_gives_everyone_their_own_coach(client, fake_claude):
    ann, bob = await _sign_in(client, "ann"), await _sign_in(client, "bob")
    calls = fake_claude([text_message("Hello Ann."), text_message("Hello Bob.")])
    await client.post("/api/messages", json={"text": "I am Ann and I collect zeppelins", "client_id": "same-client-id"}, headers=ann)
    await client.post("/api/messages", json={"text": "I am Bob", "client_id": "same-client-id"}, headers=bob)
    assert "zeppelin" not in str(calls.calls[1])
    for auth, texts in ((ann, [accounts.WELCOME, "I am Ann and I collect zeppelins", "Hello Ann."]), (bob, [accounts.WELCOME, "I am Bob", "Hello Bob."])):
        assert [m["text"] for m in (await client.get("/api/messages", headers=auth)).json()["messages"]] == texts
    assert (await client.get("/api/account", headers=ann)).json() == {"login": "ann@example.com", "telegram": False}
    again = await client.post("/api/session", json={"id_token": "ann"})
    assert again.json()["new"] is False
    assert len((await client.get("/api/messages", headers={"Authorization": "Bearer " + again.json()["token"]})).json()["messages"]) == 3
    with tenant.as_user(await _user_id("ann")):
        async with dbmod.session() as db:
            assert (await dbmod.get_settings(db)).timezone == "Europe/Luxembourg"


async def test_bad_sign_ins_are_refused(client, monkeypatch):
    assert (await client.post("/api/session", json={"id_token": "bad"})).status_code == 403
    monkeypatch.setattr(accounts, "config", type(config)(signups_open=False))
    assert (await client.post("/api/session", json={"id_token": "new"})).status_code == 403
    async with dbmod.system_session() as db:
        assert (await db.execute(select(func.count()).select_from(Account))).scalar() == 1


async def test_token_check(database, monkeypatch):
    project = "my-project"
    good = {"iss": f"https://securetoken.google.com/{project}", "sub": "u1", "email": "a@b.c", "email_verified": True}
    monkeypatch.setattr(accounts, "config", type(config)(firebase_service_account='{"project_id": "my-project"}'))
    from google.oauth2 import id_token

    asked = []

    def check(claims):
        def fake(token, request, audience=None, clock_skew_in_seconds=0):
            asked.append(audience)
            return claims
        monkeypatch.setattr(id_token, "verify_firebase_token", fake)

    check(good)
    assert (await accounts.verify("t"))["sub"] == "u1" and asked == [project]
    for change in ({"iss": "https://accounts.google.com"}, {"sub": ""}, {"email_verified": False}, {"email_verified": None}):
        check({**good, **change})
        with pytest.raises(accounts.SignInError):
            await accounts.verify("t")
    monkeypatch.undo()
    monkeypatch.setattr(accounts, "config", type(config)(firebase_service_account='{"project_id": "my-project"}'))
    with pytest.raises(accounts.SignInError):  # the real check, on rubbish
        await accounts.verify("not.a.token")


async def test_owner_keeps_everything_and_can_add_a_login(client):
    with tenant.as_user(tenant.OWNER_ID):
        await _fill("cherry")
        code = await mobile_api.new_pairing_code()
    token = (await client.post("/api/pair", json={"code": code})).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/api/account", headers=auth)).json() == {"login": None, "telegram": False}
    await _sign_in(client, "bob")
    assert (await client.post("/api/account/login", json={"id_token": "bob"}, headers=auth)).status_code == 409
    assert (await client.post("/api/account/login", json={"id_token": "lars"}, headers=auth)).json() == {"login": "lars@example.com"}
    assert (await client.post("/api/account/login", json={"id_token": "other"}, headers=auth)).status_code == 409
    other_phone = await _sign_in(client, "lars")
    assert "cherry" in str((await client.get("/api/tracking", headers=other_phone)).json())


async def test_deleting_an_account_removes_all_of_it_and_nothing_else(client, fake_claude):
    ann, bob = await _sign_in(client, "ann"), await _sign_in(client, "bob")
    ann_id, bob_id = await _user_id("ann"), await _user_id("bob")
    for user, word in ((ann_id, "apple"), (bob_id, "banana")):
        with tenant.as_user(user):
            await _fill(word)

    async def snapshot():
        async with dbmod.system_session() as db:
            return {m.__name__: sorted(r.user_id for r in (await db.execute(select(m))).scalars()) for m in accounts.personal_tables()}

    before = await snapshot()
    assert (await client.delete("/api/account", headers=ann)).status_code == 200
    after = await snapshot()
    assert all(ann_id not in users for users in after.values())
    assert after == {name: [u for u in users if u != ann_id] for name, users in before.items()}
    assert client.deleted_logins == ["uid-ann"]
    assert (await client.get("/api/messages", headers=ann)).status_code == 401
    assert (await client.get("/api/messages", headers=bob)).status_code == 200
    fake_claude([text_message("ghost")])
    with tenant.as_user(ann_id), pytest.raises(tenant.NoUser):  # an answer that was still waiting its turn
        await engine.run_turn(user_text="still there?")
    assert await snapshot() == after


async def test_owner_deleting_their_account_keeps_telegram_working(client):
    with tenant.as_user(tenant.OWNER_ID):
        await _fill("cherry")
        async with dbmod.session() as db:
            (await dbmod.get_settings(db)).chat_id = 77
            await db.commit()
        await accounts.delete_everything()
        async with dbmod.session() as db:
            settings = await dbmod.get_settings(db)
            assert settings.chat_id == 77 and settings.crisis_contacts == "" and settings.orientation_state == "not_started"
            assert not (await db.execute(select(Goal))).scalars().all()


# ------------------------------------------------------------------ messages he starts, and limits


async def test_reminders_go_to_the_right_phone(client, fake_claude, monkeypatch):
    ann, bob = await _sign_in(client, "ann"), await _sign_in(client, "bob")
    await client.put("/api/push-token", json={"push_token": "phone-a"}, headers=ann)
    await client.put("/api/push-token", json={"push_token": "phone-b"}, headers=bob)
    noon = (utcnow() + timedelta(days=1)).replace(hour=11, minute=0)
    for who, word in (("ann", "apple"), ("bob", "banana")):
        with tenant.as_user(await _user_id(who)):
            async with dbmod.session() as db:
                await db.execute(delete(Reminder))
                await dbmod.kv_set(db, "nightly_date", noon.date().isoformat())
                db.add(Reminder(kind="reminder", due_at=noon, text=f"{word} reminder"))
                await db.commit()
    with tenant.as_user(tenant.OWNER_ID):
        async with dbmod.session() as db:
            await dbmod.kv_set(db, "nightly_date", noon.date().isoformat())
            await db.commit()

    def answer(kwargs):
        text = kwargs["messages"][-1]["content"]
        return text_message("apple time" if "apple reminder" in text else "banana time")

    fake_claude([answer, answer])
    sent = []

    async def post(client_, url, access, message):
        sent.append((message["message"]["token"], message["message"]["data"]["message"]))
        return httpx.Response(200)

    async def access():
        return "p", "t"

    async def no_telegram(*a, **k):
        raise AssertionError("guests have no Telegram")

    monkeypatch.setattr(push, "enabled", lambda: True)
    monkeypatch.setattr(push, "_access", access)
    monkeypatch.setattr(push, "_post", post)
    monkeypatch.setattr(telegram_api, "call", no_telegram)
    assert await scheduler.tick(delivery.deliver_proactive, now=noon) == ["sent", "sent"]
    assert sorted(sent) == [("phone-a", "apple time"), ("phone-b", "banana time")]


async def test_one_users_trouble_does_not_stop_the_others(client, fake_claude):
    now = (utcnow() + timedelta(days=1)).replace(hour=11, minute=0)
    for who in ("ann", "bob"):
        await _sign_in(client, who)
        with tenant.as_user(await _user_id(who)):
            async with dbmod.session() as db:
                await dbmod.kv_set(db, "nightly_date", now.date().isoformat())
                db.add(Reminder(kind="reminder", due_at=now, text=who))
                await db.commit()

    def answer(kwargs):
        if "Reminder due: ann" in kwargs["messages"][-1]["content"]:
            raise RuntimeError("boom")
        return text_message("for bob")

    fake_claude([answer, answer])
    got = []

    async def deliver(text, kind, options=()):
        got.append((tenant.current(), text))
        return True

    with pytest.raises(RuntimeError):
        await scheduler.tick(deliver, now=now)
    assert got == [(await _user_id("bob"), "for bob")]


async def test_check_ins_start_once_notifications_work_and_stop_after_a_long_silence(client):
    auth = await _sign_in(client, "ann")
    ann = await _user_id("ann")
    later = (utcnow() + timedelta(days=3)).date()  # well clear of today, which gets planned below
    with tenant.as_user(ann):
        assert await scheduler.plan_checkins_for_day(later) == []
    await client.put("/api/push-token", json={"push_token": "phone-a"}, headers=auth)
    with tenant.as_user(ann):
        assert await scheduler.plan_checkins_for_day(later)
        async with dbmod.system_session() as db:
            (await db.get(Account, ann)).last_active_at = utcnow() - timedelta(days=15)
            await db.commit()
        assert await scheduler.plan_checkins_for_day(later + timedelta(days=1)) == []
        assert await limits.touch() is True and await limits.dormant() is False


async def test_guests_have_limits_and_the_owner_does_not(client, fake_claude, monkeypatch):
    auth = await _sign_in(client, "ann")
    monkeypatch.setattr(limits, "config", type(config)(guest_daily_messages=2))
    calls = fake_claude([text_message("a"), text_message("b"), text_message("c")])

    async def say(n):
        return (await client.post("/api/messages", json={"text": "hi", "client_id": f"message-{n}"}, headers=auth)).json()["text"]

    assert [await say(i) for i in range(4)] == ["a", "b", limits.TOO_MANY, limits.TOO_MANY]
    assert len(calls.calls) == 2
    with tenant.as_user(tenant.OWNER_ID):
        assert [await limits.count_message() for _ in range(4)] == [None] * 4


async def test_guests_share_a_daily_budget(client, fake_claude, monkeypatch):
    ann, bob = await _sign_in(client, "ann"), await _sign_in(client, "bob")
    fake_claude([text_message("a"), text_message("b")])
    assert (await client.post("/api/messages", json={"text": "hi", "client_id": "message-1"}, headers=ann)).json()["text"] == "a"
    async with dbmod.system_session() as db:
        spent = (await db.execute(select(GuestSpend.micro_usd))).scalar_one()
    assert spent == round((100 * config.price_input + 20 * config.price_output + 50 * config.price_cache_read))
    monkeypatch.setattr(limits, "config", type(config)(guest_daily_budget_usd=spent / 2_000_000))
    assert (await client.post("/api/messages", json={"text": "hi", "client_id": "message-2"}, headers=bob)).json()["text"] == limits.TOO_BUSY
    await client.delete("/api/account", headers=ann)  # starting over doesn't reset it
    again = await _sign_in(client, "ann")
    assert (await client.post("/api/messages", json={"text": "hi", "client_id": "message-3"}, headers=again)).json()["text"] == limits.TOO_BUSY


async def test_calendar_is_the_owners_alone(client, monkeypatch):
    monkeypatch.setattr(gcal, "config", type(config)(google_client_id="a", google_client_secret="b", token_encryption_key="c", public_base_url="https://x"))

    async def events(*a):
        return [{"summary": "Secret meeting", "start": {"dateTime": "2099-01-01T10:00:00Z"}, "end": {"dateTime": "2099-01-01T11:00:00Z"}}]

    monkeypatch.setattr(gcal, "list_events", events)
    context.clear_calendar_cache()
    await _sign_in(client, "ann")
    for user, sees in ((tenant.OWNER_ID, True), (await _user_id("ann"), False)):
        with tenant.as_user(user):
            async with dbmod.session() as db:
                settings = await dbmod.get_settings(db)
                settings.timezone = "Europe/Luxembourg"
                assert ("Secret meeting" in await context.calendar_block(db, settings)) is sees
                if not sees:
                    with pytest.raises(gcal.NotConfigured):
                        await gcal.start_auth(db)
    context.clear_calendar_cache()
