from __future__ import annotations

from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.prompts import PHONE_RECEPTIONIST_PROMPT


class Settings(BaseSettings):
    # Agent system prompt; editable at runtime via the dashboard (AGENT_PROMPT
    # env overrides the default from app/prompts.py).
    agent_prompt: str = PHONE_RECEPTIONIST_PROMPT
    # Realtime voice LLM provider: "openai" (GPT Realtime) or "xai" (Grok Voice).
    llm_provider: str = "openai"
    openai_api_key: Optional[str] = None
    openai_realtime_model: str = "gpt-realtime-2"
    openai_voice: str = "marin"
    xai_api_key: Optional[str] = None
    xai_realtime_base_url: str = "wss://api.x.ai/v1/realtime"
    xai_realtime_model: str = "grok-voice-think-fast-1.0"
    xai_voice: str = "ara"
    # Grok Voice bills per minute, not per token.
    xai_price_per_minute: float = 0.05
    public_base_url: str = "http://localhost:8000"
    vonage_number: str = "17607090100"
    # Played by Vonage TTS in the answer NCCO, before the WebSocket leg is up:
    # the caller hears it instantly while the OpenAI session connects.
    greeting_text: str = "Hi! You've reached Bass Towing Service. How can I help you?"
    greeting_language: str = "en-US"
    vonage_ws_auth_token: Optional[str] = None
    vonage_application_id: Optional[str] = None
    vonage_private_key: Optional[str] = None
    emergency_transfer_number: Optional[str] = None
    # Native Vonage call recording (NCCO `record` action). Off by default —
    # recording may require caller consent depending on jurisdiction.
    recording_enabled: bool = False
    recording_format: str = "mp3"
    recording_channels: int = 2
    recording_beep: bool = False
    dashboard_token: Optional[str] = None
    # "Phone bill" report identity (shown on the generated statement).
    account_holder: str = ""
    account_document: str = ""
    account_line: Optional[str] = None
    account_address: str = ""
    report_currency: str = "US$"
    redis_url: Optional[str] = None
    database_url: Optional[str] = None
    memory_ttl_days: int = 90
    memory_max_messages: int = 400
    memory_context_messages: int = 30
    openai_transcription_model: str = "gpt-4o-mini-transcribe"
    # USD per 1M tokens (gpt-realtime defaults; override via env when OpenAI
    # changes pricing or the model is swapped).
    openai_price_input_text: float = 4.0
    openai_price_input_audio: float = 32.0
    openai_price_cached_text: float = 0.40
    openai_price_cached_audio: float = 0.40
    openai_price_output_text: float = 16.0
    openai_price_output_audio: float = 64.0
    # Input transcription (gpt-4o-mini-transcribe defaults); whisper-style
    # duration billing uses the per-minute price.
    openai_price_transcription_input: float = 3.0
    openai_price_transcription_output: float = 5.0
    openai_price_transcription_per_minute: float = 0.006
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

    def realtime_url(self) -> str:
        if self.llm_provider == "xai":
            return f"{self.xai_realtime_base_url}?model={self.xai_realtime_model}"
        return self.openai_realtime_url()

    def realtime_api_key(self) -> Optional[str]:
        return self.xai_api_key if self.llm_provider == "xai" else self.openai_api_key

    def realtime_model(self) -> str:
        return self.xai_realtime_model if self.llm_provider == "xai" else self.openai_realtime_model

    def realtime_voice(self) -> str:
        return self.xai_voice if self.llm_provider == "xai" else self.openai_voice

    def realtime_pricing(self) -> dict[str, float]:
        pricing = self.openai_pricing()
        if self.llm_provider == "xai":
            pricing["per_minute"] = self.xai_price_per_minute
        return pricing

    def openai_pricing(self) -> dict[str, float]:
        return {
            "input_text": self.openai_price_input_text,
            "input_audio": self.openai_price_input_audio,
            "cached_text": self.openai_price_cached_text,
            "cached_audio": self.openai_price_cached_audio,
            "output_text": self.openai_price_output_text,
            "output_audio": self.openai_price_output_audio,
            "transcription_input": self.openai_price_transcription_input,
            "transcription_output": self.openai_price_transcription_output,
            "transcription_per_minute": self.openai_price_transcription_per_minute,
        }

    def account_line_number(self) -> str:
        return self.account_line or self.vonage_number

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
