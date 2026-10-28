import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest
import republic
from bub.core import Agent
from bub.hooks.agent import AgentPlugins
from conftest import payload

from bub_speak_gate import plugin
from bub_speak_gate.config import SpeakGateConfig
from bub_speak_gate.gate import SpeakGate
from bub_speak_gate.jev import JevClient, Verdict


@pytest.mark.parametrize("force_handoff", [False, True])
async def test_real_bub_hook_fork_tape_and_provider(monkeypatch, force_handoff):
    """Real Bub lifecycle: gated input survives merge and is available next turn."""
    jev = SimpleNamespace(decide=AsyncMock(return_value=Verdict("silent", 0.99, 0)))
    summarizer = SimpleNamespace(
        summarize=AsyncMock(return_value=("讨论了 asyncio。", {"input_tokens": 200}))
    )
    config = SpeakGateConfig(handoff_token_threshold=1 if force_handoff else 30000)
    gate = SpeakGate(config, jev, summarizer)
    monkeypatch.setattr(plugin, "_gate", gate)
    requests = []

    def respond(req):
        requests.append(json.loads(req.content))
        events = [
            {"choices": [{"delta": {"content": "<no_reply/>"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 5}},
            "[DONE]",
        ]
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(f"data: {json.dumps(e) if isinstance(e, dict) else e}\n\n" for e in events),
        )

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    async with republic.get_model("openai:deepseek-v4-flash", http_client=http, api_format="chat") as model:
        agent = Agent(model=model)
        AgentPlugins(plugins=[plugin]).attach(agent)

        async def run(message):
            state = {
                "qq": {"scope": "group", "group_openid": "g1"},
                "_runtime_agent": agent,
                "session_id": "qq:group:g1",
            }
            async with agent.run(json.dumps(message), tape="test", state=state) as stream:
                return [e async for e in stream]

        await run(payload("blocked"))
        assert requests == []
        entries = await agent.tape("test").search(agent.tape("test").query())
        users = [e for e in entries if e.kind == "message" and e.payload.get("role") == "user"]
        assert len(users) == 1 and "blocked" in str(users[0].payload)
        decisions = [e for e in entries if e.payload.get("name") == "speak_gate.decision"]
        assert len(decisions) == 1 and not decisions[0].payload["data"]["allowed"]
        # The summary runs in the background; RunFinished must not wait for it.
        tasks = [g.handoff for g in gate.groups.values() if g.handoff is not None]
        assert len(tasks) == int(force_handoff)
        await asyncio.gather(*tasks)
        assert len(await agent.tape("test").anchors()) == 1
        await run(payload("mention", mentioned=True))
        if force_handoff:
            anchors = await agent.tape("test").anchors()
            assert len(anchors) == 2 and "carried_over" not in anchors[-1].state
        assert len(requests) == 1
        assert jev.decide.await_count == 1
        if not force_handoff:
            assert "blocked" in json.dumps(requests[0]["messages"])
        assert await agent.tape("test").search(agent.tape("test").query().query("blocked"))
        all_entries = await agent.tape("test").search(agent.tape("test").query())
        assert len([e for e in all_entries if e.payload.get("name") == "speak_gate.llm_call"]) == 1
        if force_handoff:
            # Context after the new anchor carries the summary to the model.
            await run(payload("mention2", mentioned=True))
            assert "讨论了 asyncio。" in json.dumps(requests[-1]["messages"], ensure_ascii=False)
    await http.aclose()


async def test_real_jev_sdk_wire_contract(monkeypatch):
    from typesafe_sdk import AsyncTypeSafeClient

    from bub_speak_gate import jev as module

    monkeypatch.setenv("TYPESAFE_API_KEY", "test-only-not-a-real-key")
    requests = []

    def respond(req):
        requests.append(json.loads(req.content))
        return httpx2.Response(
            200,
            json={
                "model": "jev-1.14.0",
                "answers": {
                    "speak": {
                        "type": "choice",
                        "choice": "silent",
                        "confidence": 0.9,
                        "probabilities": {"reply": 0.1, "silent": 0.9},
                    },
                    "relevance": {
                        "type": "score",
                        "score": 2.5,
                        "confidence": 0.7,
                        "legend": {str(i): str(i) for i in range(6)},
                        "probabilities": {str(i): 1 / 6 for i in range(6)},
                    },
                },
                "usage": {"input_tokens": 123, "output_tokens": 12},
            },
        )

    monkeypatch.setattr(
        module,
        "AsyncTypeSafeClient",
        lambda **kwargs: AsyncTypeSafeClient(
            **kwargs, compression=False, transport=httpx2.MockTransport(respond)
        ),
    )
    answer = await JevClient().decide({"persona": "friend", "recent_messages": []}, SpeakGateConfig())
    assert answer == Verdict("silent", 0.9, 5, {"input_tokens": 123, "output_tokens": 12}, "jev-1.14.0")
    assert len(requests) == 1
    assert set(requests[0]["questions"]) == {"speak", "relevance"}
    assert len(requests[0]["questions"]["relevance"]["criteria"]) <= 10


async def test_example_deepseek_wire_disables_thinking(monkeypatch):
    import yaml
    from bub.builtin.settings import AgentSettings

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only-not-a-real-key")
    config = yaml.safe_load((Path(__file__).parents[1] / "examples/config.yml").read_text())
    seen = []

    def respond(req):
        seen.append(json.loads(req.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=(
                'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            ),
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http:
        settings = AgentSettings(**config)
        settings.client_args["http_client"] = http
        agent = Agent(model=settings.chat_model())
        async with agent.run("hello", tape="wire") as stream:
            async for _ in stream:
                pass
    assert len(seen) == 1
    assert seen[0]["model"] == "deepseek-v4-flash"
    assert seen[0]["thinking"] == {"type": "disabled"}
    assert seen[0]["reasoning_effort"] == "none"
