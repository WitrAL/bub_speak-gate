import asyncio
import json

import pytest
from bub.core.events import LLMCallResult, RunFinished
from bub.core.tape import TapeEntry
from conftest import payload, request

from bub_speak_gate.gate import TURN_KEY
from bub_speak_gate.jev import Verdict


async def finish(h, state, text="收到", status="ok"):
    await h.gate.after(request(payload()), LLMCallResult(run_id="r", text=text), state)
    await h.gate.run_finished(RunFinished(state=state, tape=h.tape, status=status, steps=1, elapsed_ms=1))


async def test_mention_bypasses_jev(harness):
    h = harness
    assert await h.gate.before(request(payload(mentioned=True)), h.state()) is None
    h.jev.decide.assert_not_awaited()
    assert (await h.events())[0]["reason"] == "direct"


@pytest.mark.parametrize("confidence,blocked", [(1, True), (0.8, True), (0.79, False), (0, False)])
async def test_silent_confidence(harness, confidence, blocked):
    h = harness
    h.jev.decide.return_value = Verdict("silent", confidence, 1)
    result = await h.gate.before(request(payload()), h.state())
    assert (result is not None) == blocked
    if blocked:
        assert result.text == "<no_reply/>"
    event = (await h.events())[0]
    assert event["choice"] == "silent" and event["confidence"] == confidence
    assert event["score"] == 1 and event["allowed"] == (not blocked)


async def test_reply_always_allowed(harness):
    h = harness
    h.jev.decide.return_value = Verdict("reply", 1, 0)
    assert await h.gate.before(request(payload()), h.state()) is None


@pytest.mark.parametrize("error", [TimeoutError(), RuntimeError("secret-body-must-not-leak")])
async def test_jev_failure_opens_without_logging_body(harness, error):
    h = harness
    h.jev.decide.side_effect = error
    assert await h.gate.before(request(payload()), h.state()) is None
    event = (await h.events())[0]
    assert event["allowed"] and event["confidence"] is None
    assert "secret-body" not in json.dumps(event)


async def test_real_timeout_bound(harness):
    h = harness
    h.gate.config.jev_timeout_seconds = 0.01

    async def hung(*args):
        await asyncio.Event().wait()

    h.jev.decide.side_effect = hung
    assert await h.gate.before(request(payload()), h.state()) is None
    assert (await h.events())[0]["reason"] == "jev_timeout"


async def test_cooldown_then_expiration_and_other_group(harness):
    h = harness
    first = h.state()
    await h.gate.before(request(payload()), first)
    await finish(h, first)
    assert await h.gate.before(request(payload("m2")), h.state()) is not None
    assert (await h.events())[-1]["reason"] == "cooldown"
    assert await h.gate.before(request(payload("m3", group="g2")), h.state("g2")) is None
    h.now[0] += 60
    assert await h.gate.before(request(payload("m4")), h.state()) is None


async def test_mention_and_quote_bypass_cooldown(harness):
    h = harness
    first = h.state()
    await h.gate.before(request(payload()), first)
    await finish(h, first)
    h.jev.decide.reset_mock()
    assert await h.gate.before(request(payload("m2", mentioned=True)), h.state()) is None
    quote = payload("m3", message_type=101, quoted_messages=[{"sender_name": "小布", "message": "hello"}])
    assert await h.gate.before(request(quote), h.state()) is None
    h.jev.decide.assert_not_awaited()


async def test_quoted_previous_reply_without_author_name(harness):
    h = harness
    await h.tape.store.append(
        h.tape.name, TapeEntry.message({"role": "assistant", "content": "采用 asyncio"})
    )
    quote = payload(message_type=101, quoted_messages=[{"message": "采用 asyncio"}])
    assert await h.gate.before(request(quote), h.state()) is None
    h.jev.decide.assert_not_awaited()


@pytest.mark.parametrize("message_type,name", [(102, "小布"), (103, "小布"), (101, "其他群友")])
async def test_forward_or_other_quote_not_direct(harness, message_type, name):
    h = harness
    h.jev.decide.return_value = Verdict("silent", 1, 0)
    message = payload(message_type=message_type, quoted_messages=[{"sender_name": name, "message": "hello"}])
    assert await h.gate.before(request(message), h.state()) is not None
    h.jev.decide.assert_awaited_once()


async def test_cooldown_restored_from_tape_after_restart(harness):
    h = harness
    first = h.state()
    await h.gate.before(request(payload()), first)
    await finish(h, first)
    h.gate.groups.clear()
    assert await h.gate.before(request(payload("m2")), h.state()) is not None


async def test_silence_does_not_consume_cooldown(harness):
    h = harness
    first = h.state()
    await h.gate.before(request(payload()), first)
    await finish(h, first, "<no_reply/>")
    assert await h.gate.before(request(payload("m2")), h.state()) is None


async def test_cancel_releases_reservation(harness):
    h = harness
    first = h.state()
    await h.gate.before(request(payload()), first)
    await h.gate.run_finished(
        RunFinished(state=first, tape=h.tape, status="cancelled", steps=0, elapsed_ms=1)
    )
    assert await h.gate.before(request(payload("m2")), h.state()) is None


async def test_inflight_reservation_prevents_race(harness):
    h = harness
    results = await asyncio.gather(
        h.gate.before(request(payload()), h.state()),
        h.gate.before(request(payload("m2")), h.state()),
    )
    assert sum(r is None for r in results) == 1
    h.jev.decide.assert_awaited_once()


async def test_batch_mention_anywhere_and_no_repeat_on_tool_step(harness):
    h = harness
    state = h.state()
    req = request(payload(mentioned=True), payload("m2"))
    assert await h.gate.before(req, state) is None
    assert await h.gate.before(req, state) is None
    assert len(await h.events()) == 1
    assert (await h.events())[0]["message_count"] == 2


async def test_steering_messages_counted_without_abandoning_tool_loop(harness):
    h = harness
    state = h.state()
    await h.gate.before(request(payload()), state)
    assert await h.gate.before(request(payload(), payload("m2")), state) is None
    assert (await h.events())[-1]["reason"] == "ongoing_turn"
    assert sum(e["message_count"] for e in await h.events()) == 2
    h.jev.decide.assert_awaited_once()


async def test_last_n_across_anchor_and_no_historical_mention_bypass(harness):
    h = harness
    h.gate.config.recent_messages = 2
    for i in range(4):
        await h.tape.store.append(
            h.tape.name,
            TapeEntry.message({"role": "user", "content": json.dumps(payload(str(i), mentioned=True))}),
        )
    await h.tape.handoff(name="new-phase", state={"summary": "old discussion"})
    await h.gate.before(request(payload("new")), h.state())
    sent = h.jev.decide.await_args.args[0]
    assert [m["message_id"] for m in sent["recent_messages"]] == ["3", "new"]
    assert sent["recent_messages"][-1]["sender_name"] == "阿林"
    assert sent["recent_messages"][-1]["was_mentioned"] is False


async def test_handoff_preserves_all_entries_and_summary(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "old original"}))
    before = await h.tape.search(h.tape.query())
    state = h.state()
    key = state[TURN_KEY].group_key
    from bub_speak_gate.gate import GroupState

    await h.gate.handoff(h.tape, h.gate.groups.setdefault(key, GroupState()))
    after = await h.tape.search(h.tape.query())
    assert after[: len(before)] == before
    assert (await h.tape.anchors())[-1].state["summary"].startswith("话题")
    assert await h.tape.search(h.tape.query().query("old original"))
    assert h.summarizer.summarize.await_args.args[0][-1]["payload"]["content"] == "old original"


async def test_handoff_failure_keeps_anchor_and_retries_later(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    h.summarizer.summarize.side_effect = TimeoutError()
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "original"}))
    from bub_speak_gate.gate import GroupState

    group = GroupState()
    await h.gate.handoff(h.tape, group)
    await h.gate.handoff(h.tape, group)
    assert len(await h.tape.anchors()) == 1
    h.summarizer.summarize.assert_awaited_once()
    h.now[0] += 61
    await h.gate.handoff(h.tape, group)
    assert h.summarizer.summarize.await_count == 2


async def test_non_group_is_ignored(harness):
    h = harness
    assert await h.gate.before(request(payload()), {"qq": {"scope": "c2c"}}) is None
    assert not await h.events()
