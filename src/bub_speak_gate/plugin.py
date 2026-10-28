from pathlib import Path

import bub
from bub import hookimpl
from bub_qq.config import QQConfig

from .config import SpeakGateConfig
from .gate import SpeakGate, is_group

_gate: SpeakGate | None = None


def gate() -> SpeakGate:
    global _gate
    if _gate is None:
        _gate = SpeakGate(config=bub.ensure_config(SpeakGateConfig))
    return _gate


def validate_qq(config: QQConfig) -> None:
    if not config.admin_users.strip():
        raise ValueError("bub-speak-gate requires qq.admin_users")
    if config.group_tool_policy != "restricted":
        raise ValueError("bub-speak-gate requires qq.group_tool_policy=restricted")
    for name, value in (("receive_mode", "websocket"), ("group_wake", "all"), ("reply_mode", "direct")):
        if getattr(config, name) != value:
            raise ValueError(f"bub-speak-gate requires qq.{name}={value}")


def validate_runtime() -> None:
    from bub.core import events
    from bub.hooks import BubHookSpecs

    if not hasattr(BubHookSpecs, "provide_tools") or not hasattr(events, "MessagesPending"):
        raise RuntimeError("Unsupported Bub API; install the pinned upstream-overrides.txt source versions")


@hookimpl
async def provide_lifespan():
    # Lifespan errors abort gateway startup; interception-hook exceptions are fail-open in Bub.
    validate_runtime()
    validate_qq(bub.ensure_config(QQConfig))
    service = gate()
    try:
        yield
    finally:
        await service.aclose()


@hookimpl
def system_prompt(prompt, state):
    if not is_group(state):
        return None
    service = gate()
    service.attach(state["_runtime_agent"])
    persona = service.config.persona(Path(state.get("_runtime_workspace", ".")))
    return (
        f"<speak_gate_persona>\n{persona}\n</speak_gate_persona>\n"
        "仅在确实有帮助时参与群聊；即使已放行也可以仅输出 <no_reply/> 保持沉默。"
        "旧话题需要查证时使用 tape.search。"
    )


@hookimpl(tryfirst=True)
async def before_llm_call(request, state):
    return await gate().before(request, state)


@hookimpl
async def after_llm_call(request, result, state):
    await gate().after(request, result, state)
