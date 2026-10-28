"""Read-only statistics using Bub's store API (no file-layout assumptions)."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import bub
from bub.configure import load
from bub.core.store import FileTapeStore, TapeQuery

from .config import SpeakGateConfig


def usage_cost(usage: dict, config: SpeakGateConfig) -> float:
    inputs = usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0
    outputs = usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0
    cached = usage.get("cached_tokens", usage.get("prompt_cache_hit_tokens", 0)) or 0
    cached = min(inputs, max(0, cached))
    return (
        (inputs - cached) * config.main_input_usd_per_million
        + cached * config.main_cached_input_usd_per_million
        + outputs * config.main_output_usd_per_million
    ) / 1_000_000


def report(store, config: SpeakGateConfig, now=None, hours=24, tape_name=None) -> dict:
    now = now or datetime.now(UTC)
    start = now - timedelta(hours=hours)
    tapes = [tape_name] if tape_name else store.list_tapes()
    decisions, calls, summaries = [], [], []
    for name in tapes:
        query = (
            TapeQuery(tape=name, store=store).kinds("event").between_dates(start.isoformat(), now.isoformat())
        )
        for entry in store.fetch_all(query):
            event = entry.payload.get("name")
            data = entry.payload.get("data", {})
            if event == "speak_gate.decision":
                decisions.append(data)
            elif event == "speak_gate.llm_call":
                calls.append(data)
            elif event == "speak_gate.summary_call":
                summaries.append(data)
    messages = sum(d.get("message_count", 1) for d in decisions)
    blocked = sum(d.get("message_count", 1) for d in decisions if not d["allowed"])
    jev_cost = sum(
        d.get("jev_usage", {}).get("input_tokens", 0) * config.jev_input_usd_per_million / 1_000_000
        for d in decisions
    )
    main_cost = sum(usage_cost(c.get("usage", {}), config) for c in calls)
    summary_cost = sum(usage_cost(c.get("usage", {}), config) for c in summaries)
    return {
        "from_utc": start.isoformat(),
        "to_utc": now.isoformat(),
        "messages": messages,
        "decision_batches": len(decisions),
        "blocked_messages": blocked,
        "block_rate": blocked / messages if messages else 0,
        "allowed_batches": sum(d["allowed"] for d in decisions),
        "main_model_calls": len(calls),
        "main_model_errors": sum(not c["success"] for c in calls),
        "jev_calls": sum(d.get("jev_called", False) for d in decisions),
        "summary_calls": len(summaries),
        "summary_failed_calls": sum(not c.get("success", True) for c in summaries),
        "usage_missing_calls": sum(not c.get("usage") for c in [*calls, *summaries])
        + sum(d.get("jev_called", False) and not d.get("jev_usage") for d in decisions),
        "estimated_usd": {
            "jev": round(jev_cost, 8),
            "main": round(main_cost, 8),
            "summary": round(summary_cost, 8),
            "total": round(jev_cost + main_cost + summary_cost, 8),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="QQ speak-gate tape statistics, last 24 hours by default")
    parser.add_argument("--config", type=Path, default=Path.home() / ".bub/config.yml")
    parser.add_argument("--tape-dir", type=Path, default=Path.home() / ".bub/tapes")
    parser.add_argument("--tape", help="One exact Bub tape name; defaults to all tapes")
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.hours <= 0:
        parser.error("--hours must be positive")
    if not args.tape_dir.is_dir():
        parser.error("--tape-dir must be an existing directory")
    load(args.config)
    result = report(
        FileTapeStore(args.tape_dir),
        bub.ensure_config(SpeakGateConfig),
        hours=args.hours,
        tape_name=args.tape,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"过去 {args.hours:g} 小时：消息 {result['messages']} 条，决策 {result['decision_batches']} 批")
    print(f"拦截 {result['blocked_messages']} 条，拦截率 {result['block_rate']:.2%}")
    print(f"主模型调用 {result['main_model_calls']} 次（错误 {result['main_model_errors']} 次）")
    print(
        f"Jev 调用 {result['jev_calls']} 次，handoff 摘要调用 {result['summary_calls']} 次"
        f"（失败 {result['summary_failed_calls']} 次）"
    )
    costs = result["estimated_usd"]
    print(
        f"估算费用 USD {costs['total']:.6f} "
        f"（Jev {costs['jev']:.6f} / 主模型 {costs['main']:.6f} / 摘要 {costs['summary']:.6f}）"
    )
    if result["usage_missing_calls"]:
        print(
            f"有 {result['usage_missing_calls']} 次调用缺少 usage，未计其费用；取消中的调用需对照供应商账单。"
        )


if __name__ == "__main__":
    main()
