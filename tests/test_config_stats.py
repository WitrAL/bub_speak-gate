from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from bub.core.store import FileTapeStore
from bub.core.tape import TapeEntry
from bub_qq.config import QQConfig
from pydantic import ValidationError

from bub_speak_gate.config import SpeakGateConfig
from bub_speak_gate.plugin import validate_qq
from bub_speak_gate.stats import report


def test_env_overrides_yaml_values(monkeypatch):
    monkeypatch.setenv("BUB_SPEAKGATE_COOLDOWN", "7")
    monkeypatch.setenv("BUB_SPEAKGATE_RECENT_MESSAGES", "9")
    monkeypatch.setenv("BUB_SPEAKGATE_BOT_NAMES", '["小布","Bub"]')
    config = SpeakGateConfig(cooldown=100)
    assert config.cooldown == 7 and config.recent_messages == 9
    assert config.bot_names == ["小布", "Bub"]


@pytest.mark.parametrize(
    "config",
    [{"confidence_threshold": 1.1}, {"cooldown": -1}, {"recent_messages": 0}, {"api_key": "not-allowed"}],
)
def test_invalid_config_fails(config):
    with pytest.raises(ValidationError):
        SpeakGateConfig(**config)


def test_required_safety_and_qq_settings():
    valid = {
        "admin_users": "group:g:u",
        "group_tool_policy": "restricted",
        "receive_mode": "websocket",
        "reply_mode": "direct",
        "group_wake": "all",
    }
    validate_qq(QQConfig(**valid))
    for key, value in (
        ("admin_users", ""),
        ("group_tool_policy", "open"),
        ("reply_mode", "tool"),
        ("receive_mode", "webhook"),
        ("group_wake", "mention"),
    ):
        with pytest.raises(ValueError):
            validate_qq(QQConfig(**{**valid, key: value}))


def test_stats_file_tape_last_24h_and_actual_calls(tmp_path):
    store = FileTapeStore(tmp_path)
    name = "workspace__session"
    now = datetime(2026, 10, 28, tzinfo=UTC)

    def append(event, data, hours=1):
        store.append(
            name, replace(TapeEntry.event(event, data), date=(now - timedelta(hours=hours)).isoformat())
        )

    append(
        "speak_gate.decision",
        {"message_count": 3, "allowed": False, "jev_called": True, "jev_usage": {"input_tokens": 1000}},
    )
    append("speak_gate.decision", {"message_count": 1, "allowed": True, "jev_called": False})
    append("speak_gate.decision", {"message_count": 99, "allowed": True}, hours=25)
    append("speak_gate.llm_call", {"success": True, "usage": {"input_tokens": 1000, "output_tokens": 100}})
    append("speak_gate.llm_call", {"success": True, "usage": {"input_tokens": 1000, "cached_tokens": 500}})
    append("speak_gate.summary_call", {"success": True, "usage": {"prompt_tokens": 1000}})
    append("speak_gate.summary_call", {"success": False, "usage": {}})  # timed out; billing unknown
    append("run", {"usage": {"input_tokens": 99999999}})  # never double-count Bub run event
    result = report(store, SpeakGateConfig(), now=now)
    assert result["messages"] == 4 and result["block_rate"] == 0.75
    assert result["allowed_batches"] == 1 and result["main_model_calls"] == 2
    assert result["estimated_usd"]["total"] == pytest.approx(0.000915)
    assert result["summary_calls"] == 2 and result["summary_failed_calls"] == 1
    assert result["usage_missing_calls"] == 1
