import json

import httpx
import pytest

from bub_speak_gate import maintenance
from bub_speak_gate.config import SpeakGateConfig


@pytest.mark.parametrize("finish_reason", ["stop", "length"])
async def test_summary_wire_and_truncated_result(monkeypatch, finish_reason):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    original = httpx.AsyncClient
    seen = []

    def respond(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "话题与关键结论"}, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            },
        )

    monkeypatch.setattr(
        maintenance.httpx,
        "AsyncClient",
        lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(respond)),
    )
    entries = [{"kind": "message", "payload": {"role": "user", "content": "完整的原始讨论" * 100}}]
    if finish_reason == "stop":
        summary, usage = await maintenance.Summarizer().summarize(entries, SpeakGateConfig())
        assert summary == "话题与关键结论" and usage["prompt_tokens"] == 10
    else:
        with pytest.raises(maintenance.SummaryError, match="Incomplete") as error:
            await maintenance.Summarizer().summarize(entries, SpeakGateConfig())
        assert error.value.sent and error.value.usage == {"prompt_tokens": 10, "completion_tokens": 3}
    assert seen[0]["thinking"] == {"type": "disabled"}
    assert json.loads(seen[0]["messages"][1]["content"]) == entries


async def test_summary_relay_endpoint_and_key_env(monkeypatch):
    monkeypatch.setenv("BUB_RELAY_API_KEY", "relay-key")
    original = httpx.AsyncClient
    seen = []

    def respond(request):
        seen.append(request)
        body = {"choices": [{"message": {"content": "摘要"}, "finish_reason": "stop"}], "usage": {}}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(
        maintenance.httpx,
        "AsyncClient",
        lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(respond)),
    )
    config = SpeakGateConfig(
        summary_api_base="https://relay.example/v1/",
        summary_api_key_env="RELAY_API_KEY",
        summary_model="deepseek-flash",
        summary_extra_body={},
    )
    assert (await maintenance.Summarizer().summarize([], config))[0] == "摘要"
    assert str(seen[0].url) == "https://relay.example/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer relay-key"
    body = json.loads(seen[0].content)
    assert body["model"] == "deepseek-flash" and "thinking" not in body


async def test_missing_key_does_not_send_summary(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("BUB_DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(maintenance.SummaryError, match="environment key") as error:
        await maintenance.Summarizer().summarize([], SpeakGateConfig())
    assert not error.value.sent
