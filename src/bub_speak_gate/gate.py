import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from weakref import WeakSet

from bub.core.events import LLMCallDecision, RunFinished, StepStarted
from bub.core.tape import TapeEntry
from bub_qq.outbound.send_flow import is_no_reply

from .config import SpeakGateConfig
from .jev import jev_client
from .maintenance import Summarizer
from .messages import estimate_tokens, group_messages, jev_message, media_only, quote_to_bot, text_parts

TURN_KEY = "_speakgate_turn"
ANCHOR_PREFIX = "speak_gate/"
CONTEXT_KINDS = {"message", "tool_call", "tool_result"}


@dataclass
class HandoffOutcome:
    """A finished background summary of a snapshot: ``count`` context entries after anchor ``anchor``."""

    anchor: str | None
    count: int
    tokens: int
    summary: str | None = None
    usage: dict | None = None
    error: BaseException | None = None


@dataclass
class GroupState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: str | None = None
    pending_since: float = 0
    last_spoken: float = 0
    restored: bool = False
    last_handoff_attempt: float = 0
    handoff: asyncio.Task | None = None


@dataclass
class Turn:
    tape: Any
    group_key: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    seen: set[str] = field(default_factory=set)
    allowed: bool | None = None
    direct: bool = False
    reply_produced: bool = False
    last_decision_id: str | None = None
    started: bool = False


def is_group(state: dict) -> bool:
    return isinstance(state.get("qq"), dict) and state["qq"].get("scope") == "group"


async def current_phase(tape) -> tuple[Any, list[dict[str, Any]]]:
    """Return the last anchor and the model-context entries after it, in tape order."""
    anchors = await tape.anchors(limit=1)
    # last_anchor() raises on an anchorless tape, and the fork store swallows that as "no entries".
    entries = await tape.search(tape.query().last_anchor() if anchors else tape.query())
    phase = [
        {"kind": e.kind, "payload": e.payload}
        for e in entries
        if e.kind in CONTEXT_KINDS and e.meta.get("context") is not False
    ]
    return (anchors[-1] if anchors else None), phase


class SpeakGate:
    def __init__(self, config=None, jev=None, summarizer=None, clock=time.time):
        self.config = config or SpeakGateConfig()
        self.jev = jev or jev_client(self.config)
        self.summarizer = summarizer or Summarizer()
        self.clock = clock
        self.groups: dict[str, GroupState] = {}
        self.attached: WeakSet = WeakSet()

    def attach(self, agent: Any) -> None:
        if agent in self.attached:
            return
        # system_prompt is built before StepStarted, including on the first run.
        # Public events expose the ACTIVE fork, never a guessed parent tape name.
        agent.events.on(StepStarted, self.step_started)
        agent.events.on(RunFinished, self.run_finished)
        self.attached.add(agent)

    async def aclose(self) -> None:
        tasks = [g.handoff for g in self.groups.values() if g.handoff is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if close := getattr(self.jev, "aclose", None):
            await close()

    def step_started(self, event: StepStarted) -> None:
        if not is_group(event.state):
            return
        if TURN_KEY not in event.state:
            workspace = str(event.state.get("_runtime_workspace", ""))
            key = f"{workspace}|{event.state['qq']['group_openid']}"
            event.state[TURN_KEY] = Turn(tape=event.tape, group_key=key)
        else:
            event.state[TURN_KEY].tape = event.tape

    async def before(self, request, state: dict):
        if not is_group(state):
            return None
        turn: Turn = state[TURN_KEY]
        tape = turn.tape
        group = state["qq"]["group_openid"]
        group_state = self.groups.setdefault(turn.group_key, GroupState())
        if not turn.started:
            # Turn start: this turn's input is not on the tape yet, and no tool pair is open.
            turn.started = True
            await self.finish_handoff(tape, group_state, request.run_id)
        incoming = group_messages(request.messages, group)
        if {m["message_id"] for m in incoming} <= turn.seen:
            # Tool continuations must not be re-gated or re-read the tape. No duplicate audit/cost events.
            return None if turn.allowed is not False else LLMCallDecision.finish("<no_reply/>")

        entries = await tape.search(tape.query().kinds("message"))
        history = group_messages((e.payload for e in entries), group)
        known = {m["message_id"] for m in history} | turn.seen
        batch = [m for m in incoming if m["message_id"] not in known]
        if not batch:
            turn.seen.update(m["message_id"] for m in incoming)
            return None if turn.allowed is not False else LLMCallDecision.finish("<no_reply/>")

        bot_texts = {
            text.strip()
            for e in entries
            if e.payload.get("role") == "assistant"
            for text in text_parts(e.payload.get("content"))
            if text.strip() and text.strip() != "<no_reply/>"
        }
        direct = any(m["was_mentioned"] or quote_to_bot(m, self.config.bot_names, bot_texts) for m in batch)
        recent = {m["message_id"]: m for m in [*history, *incoming]}
        recent_messages = list(recent.values())[-self.config.recent_messages :]
        async with group_state.lock:
            if not group_state.restored:
                # Recover cooldown after restart, once per group, from append-only events
                # (even before the last anchor).
                for entry in await tape.search(tape.query().kinds("event")):
                    data = entry.payload.get("data", {})
                    if (
                        entry.payload.get("name") == "speak_gate.spoken"
                        and data.get("group_key") == turn.group_key
                    ):
                        group_state.last_spoken = max(group_state.last_spoken, data.get("timestamp", 0))
                group_state.restored = True
            now = self.clock()
            record = {
                "schema_version": 1,
                "decision_id": uuid.uuid4().hex,
                "turn_id": turn.id,
                "session_id": state.get("session_id"),
                "group_openid": group,
                "message_ids": [m["message_id"] for m in batch],
                "message_count": len(batch),
                "choice": "reply",
                "confidence": None,
                "score": None,
                "allowed": True,
                "jev_ms": 0.0,
                "jev_called": False,
                "jev_usage": {},
                "direct": direct,
                "reason": "direct" if direct else "ongoing_turn",
            }
            # A reservation whose RunFinished never arrived expires, rather than muting the group forever.
            reserved = (
                group_state.pending not in (None, turn.id)
                and now - group_state.pending_since < self.config.reservation_timeout_seconds
            )
            if direct:
                turn.direct = True
            elif turn.allowed is True:
                # New steering messages can arrive within an already admitted tool loop.
                # Count them, but don't abandon in-flight tools or unfinished answers.
                pass
            elif reserved:
                record.update(choice="silent", allowed=False, reason="reserved")
            elif group_state.last_spoken > 0 and now - group_state.last_spoken < self.config.cooldown:
                record.update(choice="silent", allowed=False, reason="cooldown")
            elif self.config.skip_media_only and all(media_only(m) for m in batch):
                record.update(choice="silent", allowed=False, reason="media_only")
            else:
                started = time.perf_counter()
                record["jev_called"] = True
                try:
                    async with asyncio.timeout(self.config.jev_timeout_seconds):
                        verdict = await self.jev.decide(
                            {
                                "persona": self.config.persona(Path(state.get("_runtime_workspace", "."))),
                                "recent_messages": [jev_message(m) for m in recent_messages],
                                "current_message_ids": record["message_ids"],
                            },
                            self.config,
                        )
                    allowed = not (
                        verdict.choice == "silent" and verdict.confidence >= self.config.confidence_threshold
                    )
                    record.update(
                        choice=verdict.choice,
                        confidence=verdict.confidence,
                        score=verdict.score,
                        allowed=allowed,
                        reason="jev",
                        jev_usage=verdict.usage,
                        jev_model=verdict.model,
                    )
                except Exception as exc:
                    # Never log exception messages/HTTP bodies: those can contain credentials/chat text.
                    record.update(reason="jev_timeout" if isinstance(exc, TimeoutError) else "jev_error")
                    record["error_type"] = type(exc).__name__
                    if isinstance(getattr(exc, "code", None), str):
                        record["error_code"] = exc.code
                finally:
                    record["jev_ms"] = round((time.perf_counter() - started) * 1000, 3)
            await tape.append_event("speak_gate.decision", record, context=False, run_id=request.run_id)
            turn.seen.update(m["message_id"] for m in incoming)
            turn.allowed = record["allowed"]
            turn.last_decision_id = record["decision_id"]
            if turn.allowed and not turn.direct and group_state.pending != turn.id:
                group_state.pending = turn.id
                group_state.pending_since = now
            return None if turn.allowed else LLMCallDecision.finish("<no_reply/>")

    async def after(self, request, result, state: dict) -> None:
        turn: Turn | None = state.get(TURN_KEY)
        if turn is None:
            return
        await turn.tape.append_event(
            "speak_gate.llm_call",
            {
                "turn_id": turn.id,
                "decision_id": turn.last_decision_id,
                "model": request.model,
                "duration_ms": result.duration_ms,
                "success": result.error is None,
                "usage": result.usage or {},
            },
            context=False,
            run_id=request.run_id,
        )
        if result.error is None and not result.tool_calls:
            text = (result.text or "").strip()
            turn.reply_produced = bool(text and not is_no_reply(text))

    async def run_finished(self, event: RunFinished) -> None:
        turn: Turn | None = event.state.get(TURN_KEY)
        if turn is None:
            return
        group = self.groups.setdefault(turn.group_key, GroupState())
        try:
            async with group.lock:
                if group.pending == turn.id:
                    group.pending = None
                if event.status == "ok" and turn.reply_produced and not turn.direct:
                    group.last_spoken = self.clock()
                    await event.tape.append_event(
                        "speak_gate.spoken",
                        {"turn_id": turn.id, "group_key": turn.group_key, "timestamp": group.last_spoken},
                        context=False,
                    )
            # The recorder already committed every user message (including gated messages)
            # to this fork. RunFinished is before fork merge, and has no pending tool pairs.
            if event.status == "ok":
                await self.start_handoff(event.tape, group)
        finally:
            event.state.pop(TURN_KEY, None)

    async def start_handoff(self, tape, group: GroupState) -> None:
        """Snapshot the phase and summarize it in the background.

        Bub awaits RunFinished before the session takes its next message, so the summary call
        must not run here: it would hold up the whole group for the summary's duration.
        """
        async with group.lock:
            now = self.clock()
            if group.handoff is not None or (
                group.last_handoff_attempt
                and now - group.last_handoff_attempt < self.config.handoff_retry_seconds
            ):
                return
            anchor, phase = await current_phase(tape)
            tokens = estimate_tokens(phase, self.config.token_bytes_per_token)
            if tokens <= self.config.handoff_token_threshold:
                return
            group.last_handoff_attempt = now
            request = list(phase)
            if anchor is not None and not anchor.name.startswith(ANCHOR_PREFIX):
                # Our own anchors are followed by their state as a context message, already in the phase.
                request.insert(
                    0, {"kind": "previous_anchor", "payload": {"name": anchor.name, "state": anchor.state}}
                )
            group.handoff = asyncio.create_task(
                self.summarize(request, HandoffOutcome(anchor and anchor.name, len(phase), tokens))
            )

    async def summarize(self, request: list[dict[str, Any]], outcome: HandoffOutcome) -> HandoffOutcome:
        try:
            async with asyncio.timeout(self.config.summary_timeout_seconds):
                outcome.summary, outcome.usage = await self.summarizer.summarize(request, self.config)
        except Exception as exc:
            outcome.error = exc
        return outcome

    async def finish_handoff(self, tape, group: GroupState, run_id: str | None = None) -> None:
        """Write a finished summary as an anchor, at the start of a later turn."""
        async with group.lock:
            task = group.handoff
            if task is None or not task.done():
                return
            group.handoff = None
            if task.cancelled():
                return
            outcome: HandoffOutcome = task.result()
            exc = outcome.error
            if exc is not None:
                # Failed summaries never create a replacement/empty anchor or discard history.
                if getattr(exc, "sent", True):
                    # The request may have been billed; usage is unknown unless the provider returned it.
                    await tape.append_event(
                        "speak_gate.summary_call",
                        {"usage": getattr(exc, "usage", None) or {}, "success": False},
                        context=False,
                        run_id=run_id,
                    )
                await tape.append_event(
                    "speak_gate.summary_error",
                    {"error_type": type(exc).__name__},
                    context=False,
                    run_id=run_id,
                )
                return
            await tape.append_event(
                "speak_gate.summary_call",
                {"usage": outcome.usage, "success": True},
                context=False,
                run_id=run_id,
            )
            anchor, phase = await current_phase(tape)
            if (anchor and anchor.name) != outcome.anchor or len(phase) < outcome.count:
                # Another anchor, or a tape that no longer extends the snapshot: the summary is stale.
                await tape.append_event(
                    "speak_gate.summary_error", {"error_type": "StaleSnapshot"}, context=False, run_id=run_id
                )
                return
            state = {
                "summary": outcome.summary,
                "retrieval": "旧内容保留原始 tape；用 tape.search 找回。",
                "estimated_phase_tokens": outcome.tokens,
            }
            if carried := phase[outcome.count :]:
                # Entries recorded while the summary ran are not in it; keep them verbatim past the anchor.
                state["carried_over"] = carried
            name = f"{ANCHOR_PREFIX}{uuid.uuid4().hex}"
            await tape.handoff(name=name, state=state)
            # Bub's context starts AFTER the last anchor, so the anchor's state alone never reaches the
            # model. Restate it as the phase's first message, in the format Bub renders anchors with.
            content = f"[Anchor created: {name}]: {json.dumps(state, ensure_ascii=False)}"
            await tape.store.append(tape.name, TapeEntry.message({"role": "assistant", "content": content}))
            group.last_handoff_attempt = 0
