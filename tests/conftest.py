import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import republic
from bub.core.context import default_tape_context
from bub.core.events import LLMCallRequest, StepStarted
from bub.core.store import AsyncTapeStoreAdapter, InMemoryTapeStore
from bub.core.tape import Tape

from bub_speak_gate.config import SpeakGateConfig
from bub_speak_gate.gate import SpeakGate
from bub_speak_gate.jev import Verdict


def payload(message_id="m1", *, group="g1", mentioned=False, **extra):
    return {
        "chat_type": "group",
        "group_openid": group,
        "sender_id": "u1",
        "sender_name": "阿林",
        "message_id": message_id,
        "message": "Python 怎么使用 asyncio?",
        "was_mentioned": mentioned,
        **extra,
    }


def request(*messages):
    return LLMCallRequest(
        run_id="test-run",
        model="deepseek:deepseek-v4-flash",
        messages=[republic.user(json.dumps(m, ensure_ascii=False)) for m in messages],
    )


@pytest.fixture
async def harness():
    store = InMemoryTapeStore()
    tape = Tape(AsyncTapeStoreAdapter(store), default_tape_context()).scoped("session")
    await tape.ensure_bootstrap_anchor()
    jev = SimpleNamespace(decide=AsyncMock(return_value=Verdict("reply", 0.9, 8, {"input_tokens": 100})))
    summarizer = SimpleNamespace(summarize=AsyncMock(return_value=("话题：Python。结论：使用 asyncio。", {})))
    now = [1000.0]
    gate = SpeakGate(SpeakGateConfig(bot_names=["小布"]), jev, summarizer, clock=lambda: now[0])

    def state(group="g1"):
        result = {"qq": {"scope": "group", "group_openid": group}, "session_id": f"qq:group:{group}"}
        gate.step_started(StepStarted(state=result, tape=tape, step=0, prompt=None))
        return result

    async def events(name="speak_gate.decision"):
        return [
            e.payload["data"]
            for e in await tape.search(tape.query().kinds("event"))
            if e.payload.get("name") == name
        ]

    return SimpleNamespace(
        store=store, tape=tape, jev=jev, summarizer=summarizer, gate=gate, now=now, state=state, events=events
    )
