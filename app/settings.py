from __future__ import annotations

from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    openai_api_key: Optional[str] = None
    openai_realtime_model: str = "gpt-realtime-2"
    openai_voice: str = "marin"
    public_base_url: str = "http://localhost:8000"
    vonage_number: str = "17607090100"
    vonage_ws_auth_token: Optional[str] = None
    vonage_application_id: Optional[str] = None
    vonage_private_key: Optional[str] = None
    emergency_transfer_number: Optional[str] = None
    log_level: str = "INFO"
    log_format: str = "text"
    otel_enabled: bool = False
    openai_realtime_base_url: str = "wss://api.openai.com/v1/realtime"
    openai_safety_identifier: str = "vonage-voice-bot"
    mcp_servers: Optional[str] = None
    mcp_tool_choice: str = "auto"
    mcp_auto_approve: bool = False
    max_concurrent_calls: int = 20
    max_call_duration_seconds: int = 3600
    openai_reconnect_attempts: int = 2
    langsmith_tracing: bool = False
    langsmith_api_key: Optional[str] = None
    langsmith_project: str = "vonage-voice-bot"
    langsmith_include_pii: bool = False

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    def public_http_url(self, path: str) -> str:
        return _join_url(self.public_base_url, path)

    def public_ws_url(self, path: str) -> str:
        parsed = urlsplit(_join_url(self.public_base_url, path))
        scheme = "wss" if parsed.scheme == "https" else "ws"
        return urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, parsed.fragment))

    def openai_realtime_url(self) -> str:
        return f"{self.openai_realtime_base_url}?model={self.openai_realtime_model}"

    @property
    def emergency_transfer_enabled(self) -> bool:
        return bool(
            self.vonage_application_id
            and self.vonage_private_key
            and self.emergency_transfer_number
        )


def _join_url(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    suffix = path if path.startswith("/") else f"/{path}"
    return f"{base}{suffix}"
