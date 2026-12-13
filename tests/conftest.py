import os
import sys

# Settings are read at import time, so set them before importing the app.
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_WEBHOOK_SECRET", "test-secret")
os.environ.setdefault("ALLOWED_TELEGRAM_USER_ID", "42")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("DEFAULT_TIMEZONE", "Europe/Berlin")
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("GOOGLE_CLIENT_ID", None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import itertools  # noqa: E402

import pytest  # noqa: E402
from anthropic.types.beta import BetaMessage  # noqa: E402

from app import db as dbmod  # noqa: E402
from app import tenant  # noqa: E402
from app.coach import engine  # noqa: E402

_ids = itertools.count(1)


def make_message(content: list[dict], stop_reason: str = "end_turn") -> BetaMessage:
    return BetaMessage.model_validate({
        "id": f"msg_{next(_ids)}",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 0},
    })


def text_message(text: str) -> BetaMessage:
    return make_message([{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": text}])


def tool_message(name: str, args: dict, tool_id: str | None = None) -> BetaMessage:
    return make_message(
        [{"type": "tool_use", "id": tool_id or f"toolu_{next(_ids)}", "name": name, "input": args}],
        stop_reason="tool_use",
    )


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        # deep-ish copy of messages so later appends don't change what we recorded
        self.calls.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        if not self.script:
            return text_message("(fake default reply)")
        item = self.script.pop(0)
        return item(kwargs) if callable(item) else item


class FakeClient:
    def __init__(self, script=()):
        self.messages = FakeMessages(script)
        self.beta = self


@pytest.fixture(autouse=True)
def as_the_owner(request, monkeypatch):
    """Tests that aren't about accounts run as the owner. Mark a test "no_user" to see the real behavior."""
    if not request.node.get_closest_marker("no_user"):
        real = tenant._current
        monkeypatch.setattr(tenant, "current_or_none", lambda: real.get() or tenant.OWNER_ID)


@pytest.fixture
async def database(tmp_path):
    dbmod.configure(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await dbmod.init_db()
    yield
    await dbmod.engine.dispose()


@pytest.fixture
def fake_claude():
    def install(script=()):
        client = FakeClient(script)
        engine.set_client(client)
        return client.messages

    yield install
    engine.set_client(None)


@pytest.fixture
async def with_chat(database):
    async with dbmod.session() as db:
        settings = await dbmod.get_settings(db)
        settings.chat_id = 1001
        settings.timezone = "Europe/Berlin"
        settings.orientation_state = "done"
        await db.commit()
