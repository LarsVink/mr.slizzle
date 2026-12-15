from datetime import datetime, timedelta

from sqlalchemy import select

from app import db as dbmod
from app import handlers, scheduler, telegram_api
from app.coach import engine
from app.coach.tools import ToolContext, run_tool
from app.models import Checkin, Goal, Habit, HabitLapse, KeyValue, RecentMessage, Reminder, Summary, UsageDaily
from app.timeutil import to_local, to_utc, utcnow
from tests.conftest import text_message, tool_message


async def _tool(name, args):
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        ctx = ToolContext(db=db, settings=settings)
        out = await run_tool(ctx, name, args)
        await db.commit()
        return out


# ---------------------------------------------------------------- engine


async def test_turn_runs_tools_and_saves(with_chat, fake_claude):
    calls = fake_claude([
        tool_message("create_goal", {"title": "Finish the tax form", "why": "Stop the dread", "status": "active"}),
        text_message("Saved it. What's the very first step?"),
    ])
    result = await engine.run_turn(user_text="I want to finally do my taxes")
    assert result.text == "Saved it. What's the very first step?"
    assert any(c.startswith("create_goal") for c in result.tool_calls)

    first, second = calls.calls
    # request shape
    assert first["model"] == "claude-sonnet-5-5"
    assert first["fallbacks"] == "default"
    assert first["betas"] == ["server-side-fallback-2026-07-01"]
    assert first["output_config"] == {"effort": "low"}
    assert first["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert first["system"][1]["cache_control"] == {"type": "ephemeral"}  # longer-lived marks must come first
    assert "Current context" in first["system"][1]["text"]
    assert first["tools"] is second["tools"]  # same list object every request: cache-friendly
    assert first["tools"][0] == {"type": "memory_20250818", "name": "memory"}
    assert first["messages"][-2]["role"] == "user" and first["messages"][-2]["content"][0]["text"] == "I want to finally do my taxes"
    assert first["messages"][-1]["role"] == "system" and "Now: " in first["messages"][-1]["content"]
    # within a turn the history is append-only and the tool result follows the tool call
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert second["messages"][-2]["role"] == "assistant"
    assert second["messages"][-1]["content"][0]["type"] == "tool_result"
    assert second["messages"][-1]["content"][0]["is_error"] is False

    async with dbmod.session() as db:
        goals = (await db.execute(select(Goal))).scalars().all()
        assert [g.title for g in goals] == ["Finish the tax form"]
        msgs = (await db.execute(select(RecentMessage).order_by(RecentMessage.id))).scalars().all()
        assert [(m.role, m.kind) for m in msgs] == [("user", "chat"), ("assistant", "chat")]
        usage = (await db.execute(select(UsageDaily))).scalars().all()
        assert usage[0].requests == 2


async def test_scheduler_trigger_uses_system_message(with_chat, fake_claude):
    calls = fake_claude([text_message("Hey! What's your one thing today?")])
    result = await engine.run_turn(trigger="Scheduled check-in.")
    assert result.text.startswith("Hey!")
    msgs = calls.calls[0]["messages"]
    assert msgs[-2]["role"] == "user" and "scheduler" in msgs[-2]["content"]
    assert msgs[-1]["role"] == "system" and msgs[-1]["content"].endswith("Scheduled check-in.")


async def test_skip_sentinel(with_chat, fake_claude):
    fake_claude([text_message("[[SKIP]]")])
    result = await engine.run_turn(trigger="Follow-up 1 of 3.")
    assert result.skipped and result.text == ""


async def test_refusal_gives_safe_text(with_chat, fake_claude):
    from tests.conftest import make_message

    fake_claude([make_message([], stop_reason="refusal")])
    result = await engine.run_turn(user_text="something")
    assert "emergency" in result.text or "reach out" in result.text


async def test_tool_errors_are_reported_to_claude(with_chat, fake_claude):
    calls = fake_claude([
        tool_message("create_commitment", {"plan": "x", "due_at": "not a date"}),
        text_message("Let me fix that."),
    ])
    await engine.run_turn(user_text="hi")
    result_block = calls.calls[1]["messages"][-1]["content"][0]
    assert result_block["is_error"] is True and "ISO 8601" in result_block["content"]


async def test_buffer_starts_with_user_and_marks_voice(with_chat, fake_claude):
    async with dbmod.session() as db:
        db.add(RecentMessage(role="assistant", text="Morning check-in!", kind="proactive", created_at=utcnow() - timedelta(hours=2)))
        db.add(RecentMessage(role="user", text="old stuff", created_at=utcnow() - timedelta(hours=60)))
        await db.commit()
    calls = fake_claude([text_message("ok")])
    await engine.run_turn(user_text="I went for a walk", voice=True)
    msgs = calls.calls[0]["messages"]
    assert msgs[0]["role"] == "user"
    assert all("old stuff" not in str(m["content"]) for m in msgs)
    assert msgs[1]["content"].startswith("(sent proactively)")
    assert msgs[-2]["content"][0]["text"] == "(spoken) I went for a walk"
    assert msgs[-1]["role"] == "system" and "read aloud" in msgs[-1]["content"]


def _plain(messages):
    """Messages as (role, text), so a cache mark makes no difference, like on the real API."""
    return [(m["role"], m["content"] if isinstance(m["content"], str) else m["content"][0].get("text")) for m in messages]


async def test_next_turn_starts_the_same_so_the_cache_is_reused(with_chat, fake_claude):
    """Only an unchanged beginning is billed at the cached price, so nothing that changes every turn may come early."""
    await _tool("memory", {"command": "create", "path": "/memories/profile.md", "file_text": "Works from home."})
    calls = fake_claude([text_message("Which one first?"), text_message("Good pick.")])
    await engine.run_turn(user_text="Dishes and an email")
    # things that change all the time: a new reminder and the joke notes
    await _tool("set_reminder", {"text": "email", "due_at": (utcnow() + timedelta(days=1)).isoformat(timespec="minutes")})
    await _tool("memory", {"command": "create", "path": "/memories/used-bits.md", "file_text": "sponge with a plan"})
    await engine.run_turn(user_text="The email")
    first, second = calls.calls
    assert first["system"] == second["system"] and "Works from home." in second["system"][1]["text"]
    marked = first["messages"][:-1]  # everything up to the cache mark on the last chat message
    assert "cache_control" in marked[-1]["content"][0]
    assert _plain(second["messages"])[: len(marked)] == _plain(marked)
    assert "sponge with a plan" in second["messages"][-1]["content"]
    marks = str([second["system"], second["messages"]]).count("cache_control") + ("cache_control" in second)
    assert marks <= 4  # the API's limit


async def test_old_messages_drop_out_in_blocks(with_chat):
    starts, sizes = [], []
    async with dbmod.session() as db:
        for i in range(1, 121):
            await engine.add_message(db, "user" if i % 2 else "assistant", f"m{i}")
            history = [m for m in await engine._history(db) if m["content"].startswith("m")]
            assert history[-1]["content"] == f"m{i}"
            if i > 50:
                starts.append(history[0]["content"])
                sizes.append(len(history))
    assert min(sizes) >= engine.BUFFER_MESSAGES and max(sizes) < engine.BUFFER_MESSAGES + engine.BUFFER_STEP
    assert len(set(starts)) <= 6  # over 70 messages the beginning moved only a few times


async def test_one_hour_cache_saves_are_counted_at_their_price(with_chat):
    message = text_message("hi").model_dump()
    message["usage"].update(cache_creation_input_tokens=1500, cache_creation={"ephemeral_1h_input_tokens": 1000, "ephemeral_5m_input_tokens": 500})
    await engine.record_usage(type(text_message("hi")).model_validate(message))
    async with dbmod.session() as db:
        row = (await db.execute(select(UsageDaily))).scalars().one()
        assert row.cache_write_tokens == 500 + 1600


async def test_cost_report_shows_recent_days(with_chat):
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        today = to_local(utcnow(), settings.timezone).date()
        db.add(UsageDaily(day=today, requests=10, input_tokens=100_000, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0))
        await db.commit()
    text = await handlers.cost_report()
    assert "10 AI requests, about $0.20" in text and "$0.20 for 10 requests (2.0 cents each)" in text


# ---------------------------------------------------------------- goals, commitments, habits


async def test_goal_limits_and_completion(with_chat):
    for i in range(3):
        _, err = await _tool("create_goal", {"title": f"g{i}"})
        assert not err
    text, err = await _tool("create_goal", {"title": "g4"})
    assert err and "later" in text
    text, err = await _tool("create_goal", {"title": "g4", "status": "later"})
    assert not err
    text, err = await _tool("update_goal", {"goal_id": 1, "status": "completed"})
    assert not err and "propose" in text
    async with dbmod.session() as db:
        goal = await db.get(Goal, 1)
        assert round((goal.next_checkback_at - goal.completed_at).days) == 7
        goal.next_checkback_at = utcnow() - timedelta(minutes=1)
        await db.commit()
    now = utcnow()
    await scheduler.advance_topics(["goal_checkback:1 x"], now)
    async with dbmod.session() as db:
        goal = await db.get(Goal, 1)
        assert goal.checkback_count == 1
        assert round((goal.next_checkback_at - goal.completed_at).days) == 21
    text, err = await _tool("record_goal_checkback", {"goal_id": 1, "still_holding": False})
    assert not err and "reopened" in text


async def test_commitment_creates_nudge_and_check_and_outcome_cancels(with_chat):
    due = to_local(utcnow() + timedelta(hours=2), "Europe/Berlin").strftime("%Y-%m-%dT%H:%M")
    text, err = await _tool("create_commitment", {"plan": "After lunch I open the doc", "due_at": due})
    assert not err
    async with dbmod.session() as db:
        reminders = (await db.execute(select(Reminder).order_by(Reminder.due_at))).scalars().all()
        assert [r.text.split()[0] for r in reminders] == ["NUDGE", "CHECK"]
        assert reminders[1].due_at - reminders[0].due_at == timedelta(minutes=90)
    await _tool("record_outcome", {"commitment_id": 1, "outcome": "not_done", "obstacle": "too tired"})
    async with dbmod.session() as db:
        assert {r.status for r in (await db.execute(select(Reminder))).scalars()} == {"cancelled"}


async def test_habit_lapse_restart_and_shorter_gap(with_chat):
    await _tool("create_habit", {"name": "Walk", "times_per_week": 7, "cue": "after lunch", "smallest_version": "to the corner"})
    now = utcnow()
    async with dbmod.session() as db:
        habit = await db.get(Habit, 1)
        habit.last_done_at = now - timedelta(days=20)
        await db.commit()
    assert await scheduler.detect_lapses(now) == ["Walk"]
    async with dbmod.session() as db:
        habit = await db.get(Habit, 1)
        assert habit.state == "lapsed" and habit.next_nudge_at <= utcnow()
        lapse = (await db.execute(select(HabitLapse))).scalars().one()
        assert (now - lapse.started_at).days == 19
    text, _ = await _tool("log_habit", {"habit_id": 1})
    assert "RESTARTED" in text and "19" in text

    # second lapse, shorter
    async with dbmod.session() as db:
        habit = await db.get(Habit, 1)
        habit.last_done_at = utcnow() - timedelta(days=6)
        await db.commit()
    await scheduler.detect_lapses(utcnow())
    text, _ = await _tool("log_habit", {"habit_id": 1})
    assert "shorter than the last gap" in text

    # lapsed habits are never dropped silently: only the user can retire them
    text, err = await _tool("set_habit_state", {"habit_id": 1, "state": "retired", "user_decided": False})
    assert err


async def test_lapsed_habit_nudges_spaced_out(with_chat):
    await _tool("create_habit", {"name": "Stretch", "times_per_week": 7})
    async with dbmod.session() as db:
        habit = await db.get(Habit, 1)
        habit.last_done_at = utcnow() - timedelta(days=10)
        await db.commit()
    await scheduler.detect_lapses(utcnow())
    spacing = []
    for _ in range(5):
        now = utcnow()
        await scheduler.advance_topics(["habit_lapse:1 x"], now)
        async with dbmod.session() as db:
            habit = await db.get(Habit, 1)
            spacing.append(round((habit.next_nudge_at - now).total_seconds() / 86400))
    assert spacing == [1, 3, 7, 14, 14]


async def test_orientation_progress(with_chat):
    async with dbmod.session() as db:
        s = await dbmod.get_settings(db)
        s.orientation_state = "in_progress"
        await db.commit()
    text, err = await _tool("orientation_progress", {"completed_steps": ["about_you", "adhd"]})
    assert not err and "coaching_style" in text
    text, err = await _tool("orientation_progress", {"finished": True})
    async with dbmod.session() as db:
        assert (await dbmod.get_settings(db)).orientation_state == "done"


async def test_settings_validation(with_chat):
    _, err = await _tool("update_settings", {"timezone": "Mars/Olympus"})
    assert err
    text, err = await _tool("update_settings", {"timezone": "America/New_York", "quiet_start": "23:30"})
    assert not err
    async with dbmod.session() as db:
        s = await dbmod.get_settings(db)
        assert s.timezone == "America/New_York" and s.quiet_start == "23:30"


# ---------------------------------------------------------------- scheduler


async def _at_local(hour, minute=0, day=11):
    return to_utc(datetime(2026, 12, day, hour, minute), "Europe/Berlin")


def _scheduler_at(monkeypatch, sent):
    """Runs the scheduler at a given moment, with a clock that follows along."""
    async def deliver(text, kind, options=()):
        sent.append(kind)
        return True

    async def tick_at(t):
        monkeypatch.setattr(scheduler, "utcnow", lambda: t)
        return await scheduler.tick(deliver, now=t)

    return tick_at


async def test_unanswered_reminder_gets_one_followup(with_chat, fake_claude, monkeypatch):
    fake_claude([text_message(f"message {i}") for i in range(10)])
    sent = []
    tick_at = _scheduler_at(monkeypatch, sent)
    t0 = await _at_local(10, 0)
    async with dbmod.session() as db:
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        db.add(Reminder(kind="reminder", due_at=t0, text="Laundry went in. Ask if it's hung up."))
        await db.commit()
    assert await tick_at(t0) == ["sent"]
    assert await tick_at(t0 + timedelta(minutes=179)) == []
    assert await tick_at(t0 + timedelta(minutes=180)) == ["sent"]
    assert await tick_at(t0 + timedelta(minutes=800)) == []
    assert sent == ["reminder", "followup"]


async def test_unanswered_checkin_is_not_chased_and_stops_the_next(with_chat, fake_claude, monkeypatch):
    fake_claude([text_message(f"message {i}") for i in range(10)])
    sent = []
    tick_at = _scheduler_at(monkeypatch, sent)
    t0 = await _at_local(10, 0)
    async with dbmod.session() as db:
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        for hours in (0, 5, 6):
            db.add(Reminder(kind="checkin", due_at=t0 + timedelta(hours=hours), text="check-in"))
        await db.commit()
    assert await tick_at(t0) == ["sent"]
    assert await tick_at(t0 + timedelta(hours=4)) == []  # no follow-up
    assert await tick_at(t0 + timedelta(hours=5)) == ["still waiting for an answer today"]
    async with dbmod.session() as db:  # once they answer, the next one comes as usual
        for checkin in (await db.execute(select(Checkin))).scalars():
            checkin.answered_at = t0 + timedelta(hours=5, minutes=30)
        await db.commit()
    assert await tick_at(t0 + timedelta(hours=6)) == ["sent"]
    assert sent == ["checkin", "checkin"]


async def test_silence_yesterday_does_not_stop_todays_checkin(with_chat, fake_claude, monkeypatch):
    fake_claude([text_message("hello")])
    sent = []
    tick_at = _scheduler_at(monkeypatch, sent)
    t0 = await _at_local(10, 0)
    async with dbmod.session() as db:
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        db.add(Checkin(kind="checkin", sent_at=t0 - timedelta(hours=14)))
        db.add(Reminder(kind="checkin", due_at=t0, text="check-in"))
        await db.commit()
    assert await tick_at(t0) == ["sent"]


async def test_three_followups_become_one_only_once(with_chat):
    async def followups(value=None):
        async with dbmod.session() as db:
            s = await dbmod.get_settings(db)
            if value is not None:
                s.followups = value
                await db.commit()
            return s.followups

    await followups(3)  # as it was before, on a database that hasn't been changed yet
    async with dbmod.session() as db:
        await db.delete(await db.get(KeyValue, (1, "fewer_followups")))
        await db.commit()
    await dbmod.init_db()
    assert await followups() == 1
    await followups(3)  # they ask for three again: that stays
    await dbmod.init_db()
    assert await followups() == 3


async def test_only_checkups_suggest_how_to_begin(with_chat):
    """The messages he starts himself used to ask for a tiny first action every time."""
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
    for kind, text in (("brief", ""), ("checkin", "check-in 1 of 1"), ("commitment", "NUDGE for commitment #1: call"), ("scrolling", "20")):
        trigger = scheduler._trigger_text(Reminder(kind=kind, text=text), settings, [], None, "")
        assert not any(word in trigger.lower() for word in ("tiny", "smallest", "first action", "first step", "small thing")), kind
    prompt = engine.stable_system_prompt()
    assert "When to suggest how to begin" in prompt and "small, concrete next action" not in prompt


async def test_followup_cancelled_when_user_answers(with_chat, fake_claude, monkeypatch):
    fake_claude([text_message("check-in"), text_message("reply to user")])
    sent = []

    async def deliver(text, kind, options=()):
        sent.append(kind)
        return True

    t0 = await _at_local(11, 0)
    async with dbmod.session() as db:
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        db.add(Reminder(kind="reminder", due_at=t0, text="call the dentist", follow_up=True))
        await db.commit()
    clock = {"now": t0}
    monkeypatch.setattr(scheduler, "utcnow", lambda: clock["now"])
    await scheduler.tick(deliver, now=t0)
    # the user answers (real clock, after t0 since the test date is in the future? use a fixed time)
    async with dbmod.session() as db:
        db.add(RecentMessage(role="user", text="fine thanks", created_at=t0 + timedelta(minutes=10)))
        await db.commit()
    clock["now"] = t0 + timedelta(minutes=180)
    assert await scheduler.tick(deliver, now=clock["now"]) == ["user already answered"]
    assert sent == ["reminder"]


async def test_quiet_hours_move_reminders_and_drop_followups(with_chat, fake_claude, monkeypatch):
    fake_claude()
    t = await _at_local(2, 0)
    async with dbmod.session() as db:
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        db.add(Reminder(kind="reminder", due_at=t, text="take meds"))
        db.add(Reminder(kind="followup", due_at=t, text="f", chain_id=99, followup_index=1))
        await db.commit()

    async def deliver(text, kind, options=()):
        raise AssertionError("nothing may be sent in quiet hours")

    out = await scheduler.tick(deliver, now=t)
    assert sorted(out) == ["followup in quiet hours, dropped", "moved past quiet hours"]
    async with dbmod.session() as db:
        r = (await db.execute(select(Reminder).where(Reminder.kind == "reminder"))).scalars().one()
        local = to_local(r.due_at, "Europe/Berlin")
        assert r.status == "pending" and local.hour == 8 and local.minute <= 20


async def test_paused_skips_but_keeps_repeats(with_chat, fake_claude):
    fake_claude()
    t = await _at_local(12, 0)
    async with dbmod.session() as db:
        s = await dbmod.get_settings(db)
        s.paused = True
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        db.add(Reminder(kind="reminder", due_at=t, text="water plants", repeat="daily"))
        await db.commit()

    async def deliver(text, kind, options=()):
        raise AssertionError("paused")

    assert await scheduler.tick(deliver, now=t) == ["paused"]
    async with dbmod.session() as db:
        rows = (await db.execute(select(Reminder).order_by(Reminder.id))).scalars().all()
        assert [r.status for r in rows] == ["skipped", "pending"]
        assert rows[1].due_at - rows[0].due_at == timedelta(days=1)


async def test_nightly_summarizes_purges_and_plans(with_chat, fake_claude):
    calls = fake_claude([text_message("- Talked about taxes. Committed to step one.")])
    tz = "Europe/Berlin"
    now = to_utc(datetime(2026, 12, 11, 3, 5), tz)
    async with dbmod.session() as db:
        db.add(RecentMessage(role="user", text="taxes again", created_at=to_utc(datetime(2026, 12, 10, 14, 0), tz)))
        db.add(RecentMessage(role="assistant", text="first step?", created_at=to_utc(datetime(2026, 12, 10, 14, 1), tz)))
        db.add(RecentMessage(role="user", text="ancient", created_at=now - timedelta(days=3)))
        await db.commit()
    await scheduler.nightly(datetime(2026, 12, 11).date(), now)
    async with dbmod.session() as db:
        summaries = (await db.execute(select(Summary))).scalars().all()
        assert summaries[0].kind == "daily" and "taxes" in summaries[0].text.lower()
        texts = [m.text for m in (await db.execute(select(RecentMessage))).scalars()]
        assert "ancient" not in texts and "taxes again" in texts
        checkins = (await db.execute(select(Reminder).where(Reminder.kind.in_(["checkin", "weekly_review"])))).scalars().all()
        assert 1 <= len(checkins) <= 2
    assert "taxes again" in calls.calls[0]["messages"][0]["content"]


async def test_checkin_brings_up_due_topics(with_chat, fake_claude, monkeypatch):
    calls = fake_claude([text_message("How about a short walk today?")])
    await _tool("create_habit", {"name": "Walk", "times_per_week": 7})
    async with dbmod.session() as db:
        habit = await db.get(Habit, 1)
        habit.last_done_at = utcnow() - timedelta(days=9)
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        await db.commit()
    await scheduler.detect_lapses(utcnow())
    t = await _at_local(10, 0)

    async def deliver(text, kind, options=()):
        return True

    async with dbmod.session() as db:
        db.add(Reminder(kind="checkin", due_at=t, text="check-in 1 of 1 today"))
        await db.commit()
    monkeypatch.setattr(scheduler, "utcnow", lambda: t)
    assert await scheduler.tick(deliver, now=t) == ["sent"]
    trigger = calls.calls[0]["messages"][-1]["content"]
    assert "Walk" in trigger and "lapsed" in trigger
    async with dbmod.session() as db:
        habit = await db.get(Habit, 1)
        assert habit.nudge_count == 1


# ---------------------------------------------------------------- telegram handlers


async def test_handlers_ignore_strangers_and_dedupe(database, fake_claude, monkeypatch):
    sent = []

    async def fake_send(chat_id, text):
        sent.append(text)

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(telegram_api, "send_message", fake_send)
    monkeypatch.setattr(telegram_api, "send_chat_action", noop)
    calls = fake_claude([text_message("Welcome! First question: what should I call you?")])

    await handlers.handle_update({"update_id": 1, "message": {"from": {"id": 7}, "chat": {"id": 7}, "text": "hi"}})
    assert sent == []
    update = {"update_id": 2, "message": {"from": {"id": 42}, "chat": {"id": 555}, "text": "/start"}}
    await handlers.handle_update(update)
    await handlers.handle_update(update)  # resent by Telegram
    assert sent == ["Welcome! First question: what should I call you?"]
    assert len(calls.calls) == 1
    assert "ORIENTATION IS IN PROGRESS" in calls.calls[0]["system"][1]["text"]
    async with dbmod.session() as db:
        s = await dbmod.get_settings(db)
        assert s.chat_id == 555 and s.orientation_state == "in_progress"

    await handlers.handle_update({"update_id": 3, "message": {"from": {"id": 42}, "chat": {"id": 555}, "text": "/pause"}})
    async with dbmod.session() as db:
        assert (await dbmod.get_settings(db)).paused is True
    await handlers.handle_update({"update_id": 4, "message": {"from": {"id": 42}, "chat": {"id": 555}, "text": "/forget everything yes"}})
    assert "deleted" in sent[-1]


async def test_check_back_stays_quiet_when_already_done(with_chat, fake_claude, monkeypatch):
    calls = fake_claude([text_message("Is the laundry hung up yet?"), text_message("[[SKIP]]")])
    sent = []

    async def deliver(text, kind, options=()):
        sent.append(text)
        return True

    due = await _at_local(16, 0)
    monkeypatch.setattr(scheduler, "utcnow", lambda: due)
    async with dbmod.session() as db:
        await dbmod.kv_set(db, "nightly_date", "2026-12-11")
        for i in range(2):
            db.add(Reminder(kind="reminder", due_at=due + timedelta(seconds=i), text="Laundry went into the washer. Ask if it's hung up yet."))
        await db.commit()
    assert await scheduler.tick(deliver, now=due) == ["sent"]
    assert await scheduler.tick(deliver, now=due + timedelta(seconds=1)) == ["skipped by coach"]
    assert sent == ["Is the laundry hung up yet?"]
    request = str(calls.calls[0])
    assert "Laundry went into the washer" in request and "already done, reply with [[SKIP]]" in request
    async with dbmod.session() as db:
        followups = (await db.execute(select(Reminder).where(Reminder.kind == "followup"))).scalars().all()
        assert len(followups) == 1  # only the delivered one is followed up
