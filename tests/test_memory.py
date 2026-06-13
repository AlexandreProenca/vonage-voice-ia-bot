import json

import pytest

from app.memory import ConversationMemory
from app.settings import Settings


class FakeRedis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.ttls: dict[str, int] = {}
        self.closed = False
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    async def rpush(self, key: str, value: str) -> int:
        self._check()
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    async def ltrim(self, key: str, start: int, end: int) -> None:
        self._check()
        items = self.lists.get(key, [])
        # mimic redis negative-index semantics for the trim we use
        self.lists[key] = items[start:] if end == -1 else items[start : end + 1]

    async def expire(self, key: str, seconds: int) -> None:
        self._check()
        self.ttls[key] = seconds

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        self._check()
        items = self.lists.get(key, [])
        return items[start:] if end == -1 else items[start : end + 1]

    async def aclose(self) -> None:
        self.closed = True


def make_memory(**overrides) -> tuple[ConversationMemory, FakeRedis]:
    settings = Settings(
        openai_api_key="test",
        redis_url="redis://localhost:6379/0",
        memory_max_messages=5,
        memory_context_messages=3,
        **overrides,
    )
    memory = ConversationMemory(settings)
    fake = FakeRedis()
    memory._redis = fake  # noqa: SLF001
    return memory, fake


@pytest.mark.asyncio
async def test_memory_disabled_without_redis_url() -> None:
    memory = ConversationMemory(Settings(openai_api_key="test"))
    assert not memory.enabled
    await memory.append_message("17815010100", "user", "hello")
    assert await memory.get_recent_messages("17815010100") == []
    assert await memory.build_context_instructions("17815010100") == ""


@pytest.mark.asyncio
async def test_memory_appends_trims_and_sets_ttl() -> None:
    memory, fake = make_memory()
    for index in range(7):
        await memory.append_message("17815010100", "user", f"msg {index}", call_uuid="u1")

    key = "voicebot:memory:17815010100"
    stored = [json.loads(item) for item in fake.lists[key]]
    assert len(stored) == 5  # trimmed to memory_max_messages
    assert stored[-1]["text"] == "msg 6"
    assert stored[0]["text"] == "msg 2"
    assert stored[-1]["role"] == "user"
    assert stored[-1]["call_uuid"] == "u1"
    assert fake.ttls[key] == 90 * 86400


@pytest.mark.asyncio
async def test_memory_context_instructions_contain_recent_lines() -> None:
    memory, _ = make_memory()
    await memory.append_message("17815010100", "user", "My name is Carlos, Honda Civic")
    await memory.append_message("17815010100", "assistant", "Got it Carlos!")

    context = await memory.build_context_instructions("17815010100")
    assert "## Conversation Memory" in context
    assert "user: My name is Carlos, Honda Civic" in context
    assert "assistant: Got it Carlos!" in context

    # limited to memory_context_messages most recent lines
    for index in range(5):
        await memory.append_message("17815010100", "user", f"extra {index}")
    context = await memory.build_context_instructions("17815010100")
    assert "Carlos" not in context
    assert "extra 4" in context


@pytest.mark.asyncio
async def test_memory_survives_redis_failures() -> None:
    memory, fake = make_memory()
    fake.fail = True
    await memory.append_message("17815010100", "user", "hello")
    assert await memory.get_recent_messages("17815010100") == []
    assert await memory.build_context_instructions("17815010100") == ""


@pytest.mark.asyncio
async def test_memory_close_releases_client() -> None:
    memory, fake = make_memory()
    await memory.close()
    assert fake.closed
    assert memory._redis is None  # noqa: SLF001
