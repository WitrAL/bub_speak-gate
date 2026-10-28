import json
import math
import re
from collections.abc import Iterable
from typing import Any


def text_parts(content: Any) -> Iterable[str]:
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                yield part
            elif isinstance(part, dict) and part.get("type") == "text":
                yield str(part.get("text", ""))


def group_messages(messages: Iterable[Any], group: str) -> list[dict[str, Any]]:
    """Parse only top-level QQ JSON lines, never JSON embedded inside message text."""
    result: dict[str, dict[str, Any]] = {}
    for message in messages:
        payload = message.to_dict() if hasattr(message, "to_dict") else message
        if payload.get("role") != "user":
            continue
        for text in text_parts(payload.get("content")):
            for line in text.splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("chat_type") != "group" or item.get("group_openid") != group:
                    continue
                if not isinstance(item.get("message_id"), str) or not item["message_id"]:
                    continue
                item.setdefault("sender_name", item.get("sender_id", "unknown"))
                item["was_mentioned"] = item.get("was_mentioned") is True
                result[item["message_id"]] = item
    return list(result.values())


def quote_to_bot(message: dict[str, Any], names: list[str], bot_texts: set[str]) -> bool:
    # 101 = actual reply/quote; 102/103 are forwarded/parallel records.
    if message.get("message_type") != 101:
        return False
    for quote in message.get("quoted_messages") or []:
        if not isinstance(quote, dict):
            continue
        if quote.get("sender_name") in names:
            return True
        text = str(quote.get("message") or "").strip()
        if text and text in bot_texts:
            return True
    return False


FACE = re.compile(r"<faceType=[^>]*>")


def media_only(message: dict[str, Any]) -> bool:
    """No words: an attachment or QQ sticker tags, with nothing else left once they are removed."""
    return not FACE.sub("", str(message.get("message") or "")).strip()


def jev_message(message: dict[str, Any]) -> dict[str, Any]:
    # Keep message text intact; do not send signed media URLs to a text-only decision API.
    return {
        key: message.get(key)
        for key in ("message_id", "sender_id", "sender_name", "was_mentioned", "message", "date")
    }


def estimate_tokens(value: Any, bytes_per_token: float) -> int:
    # Portable conservative heuristic, not a claim to match DeepSeek's tokenizer.
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return max(1, math.ceil(len(text.encode("utf-8")) / bytes_per_token))
