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
        # The persona may change while old replies stay in context; the model copies its own past voice.
        "上面是你在群里的身份和说话方式，每条回复都按它来；上下文里你以前的发言如果是别的语气，"
        "那是旧人设，不要模仿。"
        "不该说话时可以只输出 <no_reply/>。"
        "旧话题需要查证时使用 tape.search。"
    )


@hookimpl(tryfirst=True)
async def before_llm_call(request, state):
    return await gate().before(request, state)


@hookimpl
async def after_llm_call(request, result, state):
    await gate().after(request, result, state)
