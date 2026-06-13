from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from app.settings import Settings

logger = logging.getLogger(__name__)

MEMORY_KEY_PREFIX = "voicebot:memory:"


class ConversationMemory:
    """Long-term, per-caller conversation memory backed by Redis.

    Each caller number maps to a Redis list of transcript lines (user and
    assistant turns) shared across calls. Redis failures degrade to
    "no memory" — they must never break a live call.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._redis: Optional[Any] = None

    @property
    def enabled(self) -> bool:
        return bool(self.settings.redis_url)

    def _client(self) -> Any:
        if self._redis is None:
            import redis.asyncio as redis_asyncio

            self._redis = redis_asyncio.from_url(
                self.settings.redis_url,
                decode_responses=True,
                socket_timeout=2,
                socket_connect_timeout=2,
            )
        return self._redis

    def _key(self, caller: Optional[str]) -> str:
        return f"{MEMORY_KEY_PREFIX}{caller or 'unknown'}"

    async def append_message(
        self,
        caller: Optional[str],
        role: str,
        text: str,
        call_uuid: Optional[str] = None,
    ) -> None:
        if not self.enabled or not text:
            return
        entry = json.dumps(
            {
                "role": role,
                "text": text,
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "call_uuid": call_uuid,
            },
            ensure_ascii=False,
        )
        try:
            client = self._client()
            key = self._key(caller)
            await client.rpush(key, entry)
            await client.ltrim(key, -self.settings.memory_max_messages, -1)
            await client.expire(key, self.settings.memory_ttl_days * 86400)
        except Exception:
            logger.warning("Conversation memory write failed; continuing without it", exc_info=True)

    async def get_recent_messages(
        self, caller: Optional[str], limit: Optional[int] = None
    ) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        limit = limit or self.settings.memory_context_messages
        try:
            raw = await self._client().lrange(self._key(caller), -limit, -1)
        except Exception:
            logger.warning("Conversation memory read failed; continuing without it", exc_info=True)
            return []

        messages = []
        for item in raw:
            try:
                messages.append(json.loads(item))
            except json.JSONDecodeError:
                continue
        return messages

    async def build_context_instructions(self, caller: Optional[str]) -> str:
        messages = await self.get_recent_messages(caller)
        if not messages:
            return ""
        lines = "\n".join(
            f"[{message.get('ts', '?')}] {message.get('role', '?')}: {message.get('text', '')}"
            for message in messages
        )
        return (
            "\n\n## Conversation Memory\n"
            "You have spoken with this caller before (or earlier in this call). "
            "Recent transcript lines, oldest first:\n"
            f"{lines}\n"
            "Use this history to keep continuity: remember their name, vehicle, "
            "addresses and pending requests instead of asking again. Never read "
            "the history aloud. If it conflicts with what the caller says now, "
            "trust the caller."
        )

    async def close(self) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.aclose()
        except Exception:
            logger.debug("Redis close failed", exc_info=True)
        self._redis = None
