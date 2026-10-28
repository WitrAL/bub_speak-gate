import asyncio
import json

import pytest
from bub.core.events import LLMCallResult, RunFinished
from bub.core.tape import TapeEntry
from conftest import payload, request

from bub_speak_gate.gate import GroupState
from bub_speak_gate.jev import Verdict
from bub_speak_gate.maintenance import SummaryError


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


@pytest.mark.parametrize(
    "message,skipped",
    [("", True), ('<faceType=6,faceId="0",ext="e30=">', True), ('<faceType=1,faceId="20"> 笑死', False)],
)
async def test_media_only_skips_jev(harness, message, skipped):
    h = harness
    h.gate.config.skip_media_only = True
    result = await h.gate.before(request(payload(message=message)), h.state())
    assert (result is not None) == skipped
    assert h.jev.decide.await_count == (0 if skipped else 1)
    assert (await h.events())[0]["reason"] == ("media_only" if skipped else "jev")


async def test_media_only_still_answers_mentions(harness):
    h = harness
    h.gate.config.skip_media_only = True
    assert await h.gate.before(request(payload(message="", mentioned=True)), h.state()) is None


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


async def handoff(h, group):
    await h.gate.start_handoff(h.tape, group)
    if group.handoff is not None:
        await asyncio.wait_for(asyncio.shield(group.handoff), 1)
    await h.gate.finish_handoff(h.tape, group)


async def test_handoff_preserves_all_entries_and_summary(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "old original"}))
    before = await h.tape.search(h.tape.query())
    await handoff(h, GroupState())
    after = await h.tape.search(h.tape.query())
    assert after[: len(before)] == before
    state = (await h.tape.anchors())[-1].state
    assert state["summary"].startswith("话题") and "carried_over" not in state
    # The summary must reach the model: Bub's context excludes the anchor entry itself.
    assert "话题：Python" in str(await h.tape.read_messages())
    assert await h.tape.search(h.tape.query().query("old original"))
    assert h.summarizer.summarize.await_args.args[0][-1]["payload"]["content"] == "old original"
    assert (await h.events("speak_gate.summary_call"))[0]["success"] is True


async def test_handoff_failure_keeps_anchor_and_retries_later(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    h.summarizer.summarize.side_effect = TimeoutError()
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "original"}))
    group = GroupState()
    await handoff(h, group)
    await handoff(h, group)
    assert len(await h.tape.anchors()) == 1
    h.summarizer.summarize.assert_awaited_once()
    h.now[0] += 61
    await handoff(h, group)
    assert h.summarizer.summarize.await_count == 2
    # A timed-out request may have been billed: counted, with usage unknown.
    calls = await h.events("speak_gate.summary_call")
    assert [c["success"] for c in calls] == [False, False] and calls[0]["usage"] == {}


async def test_truncated_summary_records_billed_usage(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    usage = {"prompt_tokens": 900, "completion_tokens": 1500}
    h.summarizer.summarize.side_effect = SummaryError("Incomplete handoff summary", usage=usage)
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "original"}))
    await handoff(h, GroupState())
    assert (await h.events("speak_gate.summary_call")) == [{"usage": usage, "success": False}]
    assert len(await h.tape.anchors()) == 1


async def test_unsent_summary_is_not_counted_as_call(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    h.summarizer.summarize.side_effect = SummaryError("no key", sent=False)
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "original"}))
    await handoff(h, GroupState())
    assert not await h.events("speak_gate.summary_call")
    assert (await h.events("speak_gate.summary_error"))[0]["error_type"] == "SummaryError"


async def test_run_finished_does_not_wait_for_summary(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    release = asyncio.Event()

    async def slow(*args):
        await release.wait()
        return "话题：慢摘要。", {}

    h.summarizer.summarize.side_effect = slow
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "original"}))
    state = h.state()
    await h.gate.before(request(payload(mentioned=True)), state)
    await asyncio.wait_for(finish(h, state), 1)
    group = next(iter(h.gate.groups.values()))
    assert group.handoff is not None and not group.handoff.done()
    # The next turn is not held up by the running summary either.
    assert await asyncio.wait_for(h.gate.before(request(payload("m2", mentioned=True)), h.state()), 1) is None
    assert len(await h.tape.anchors()) == 1
    release.set()
    await group.handoff
    await h.gate.before(request(payload("m3", mentioned=True)), h.state())
    assert (await h.tape.anchors())[-1].state["summary"] == "话题：慢摘要。"


async def test_entries_recorded_during_summary_are_carried_past_anchor(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "summarized"}))
    group = GroupState()
    await h.gate.start_handoff(h.tape, group)
    await group.handoff
    late = TapeEntry.message({"role": "user", "content": "arrived during summary"})
    await h.tape.store.append(h.tape.name, late)
    await h.gate.finish_handoff(h.tape, group)
    state = (await h.tape.anchors())[-1].state
    assert state["carried_over"] == [{"kind": "message", "payload": late.payload}]
    assert "arrived during summary" in str(await h.tape.read_messages())


async def test_summary_of_superseded_phase_is_discarded(harness):
    h = harness
    h.gate.config.handoff_token_threshold = 1
    await h.tape.store.append(h.tape.name, TapeEntry.message({"role": "user", "content": "original"}))
    group = GroupState()
    await h.gate.start_handoff(h.tape, group)
    await group.handoff
    await h.tape.handoff(name="manual", state={})
    await h.gate.finish_handoff(h.tape, group)
    assert [a.name for a in await h.tape.anchors()][-1] == "manual"
    assert (await h.events("speak_gate.summary_error"))[0]["error_type"] == "StaleSnapshot"
    assert (await h.events("speak_gate.summary_call"))[0]["success"] is True


async def test_stale_reservation_expires(harness):
    h = harness
    await h.gate.before(request(payload()), h.state())  # admitted; its RunFinished never arrives
    assert await h.gate.before(request(payload("m2")), h.state()) is not None
    assert (await h.events())[-1]["reason"] == "reserved"
    h.now[0] += h.gate.config.reservation_timeout_seconds
    assert await h.gate.before(request(payload("m3")), h.state()) is None


async def test_tool_continuation_does_not_read_tape(harness, monkeypatch):
    h = harness
    state = h.state()
    req = request(payload())
    await h.gate.before(req, state)
    fetches = []
    original = h.store.fetch_all
    monkeypatch.setattr(h.store, "fetch_all", lambda query: fetches.append(query) or original(query))
    assert await h.gate.before(req, state) is None
    assert fetches == []


async def test_cooldown_restored_once_per_group(harness, monkeypatch):
    h = harness
    await h.gate.before(request(payload()), h.state())
    fetches = []
    original = h.store.fetch_all
    monkeypatch.setattr(h.store, "fetch_all", lambda query: fetches.append(query) or original(query))
    await h.gate.before(request(payload("m2", mentioned=True)), h.state())
    assert "event" not in [k for q in fetches for k in q._kinds]


async def test_non_group_is_ignored(harness):
    h = harness
    assert await h.gate.before(request(payload()), {"qq": {"scope": "c2c"}}) is None
    assert not await h.events()
