from pathlib import Path
from typing import Any, Literal

import bub
from pydantic import Field
from pydantic_settings import SettingsConfigDict

DEFAULT_PERSONA = "你是群聊中的友好助手，擅长 Python 和技术讨论。言简意赅，不抢话，不重复已有答案。"


@bub.config(name="speakgate")
class SpeakGateConfig(bub.Settings):
    model_config = SettingsConfigDict(env_prefix="BUB_SPEAKGATE_", extra="forbid")

    recent_messages: int = Field(default=20, ge=1, le=1000)
    confidence_threshold: float = Field(default=0.8, ge=0, le=1, allow_inf_nan=False)
    cooldown: float = Field(default=60, ge=0, allow_inf_nan=False)
    persona_path: str = ""
    bot_names: list[str] = Field(default_factory=list)
    jev_backend: Literal["typesafe", "viorant"] = "typesafe"
    jev_model: str = "jev-latest"
    # Off: ask Jev only whether to speak; the relevance score is logged, never used to gate.
    jev_relevance: bool = True
    # On: a batch of only stickers/images is muted without a Jev call, unless the bot is addressed.
    skip_media_only: bool = False
    jev_timeout_seconds: float = Field(default=3, gt=0, allow_inf_nan=False)
    viorant_token_path: str = "~/.bub/viorant-token.json"
    handoff_token_threshold: int = Field(default=30_000, ge=1)
    token_bytes_per_token: float = Field(default=3, gt=0, allow_inf_nan=False)
    # Credentials come only from the named environment variable; the endpoint is operator config.
    summary_api_base: str = Field(default="https://api.deepseek.com", pattern=r"^https://")
    summary_api_key_env: str = Field(default="DEEPSEEK_API_KEY", pattern=r"^[A-Z][A-Z0-9_]*$")
    summary_model: str = "deepseek-v4-flash"
    summary_extra_body: dict[str, Any] = Field(default_factory=lambda: {"thinking": {"type": "disabled"}})
    summary_timeout_seconds: float = Field(default=60, gt=0, allow_inf_nan=False)
    summary_max_tokens: int = Field(default=1500, ge=128)
    handoff_retry_seconds: float = Field(default=60, ge=0, allow_inf_nan=False)
    reservation_timeout_seconds: float = Field(default=600, gt=0, allow_inf_nan=False)
    jev_input_usd_per_million: float = Field(default=0.042, ge=0, allow_inf_nan=False)
    main_input_usd_per_million: float = Field(default=0.30, ge=0, allow_inf_nan=False)
    main_cached_input_usd_per_million: float = Field(default=0.006, ge=0, allow_inf_nan=False)
    main_output_usd_per_million: float = Field(default=1.20, ge=0, allow_inf_nan=False)

    def persona(self, workspace: Path) -> str:
        if not self.persona_path:
            return DEFAULT_PERSONA
        path = Path(self.persona_path).expanduser()
        return (path if path.is_absolute() else workspace / path).read_text(encoding="utf-8")
