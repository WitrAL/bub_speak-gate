"""Jev hosted by Viorant, reached over MCP (streamable HTTP) with an OAuth token from a one-time login."""

import argparse
import asyncio
import base64
import hashlib
import itertools
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

ISSUER = "https://jev.viorant.io"
MCP_URL = f"{ISSUER}/mcp"
# Never served: the user copies the redirected address from the browser bar after signing in.
REDIRECT_URI = "http://127.0.0.1:8976/callback"
PROTOCOL_VERSION = "2025-06-18"
DEFAULT_TOKEN_PATH = "~/.bub/viorant-token.json"


class ViorantError(RuntimeError):
    """``code`` is a fixed label safe to log; the message may quote server text."""

    def __init__(self, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


class _Unauthorized(Exception):
    pass


def _check(response: httpx.Response) -> None:
    if response.status_code == 401:
        raise _Unauthorized
    if response.is_error:
        raise ViorantError(f"HTTP {response.status_code}", code=f"http_{response.status_code}")


def _expiry(data: dict[str, Any]) -> float:
    return time.time() + float(data.get("expires_in") or 3600)


class TokenStore:
    def __init__(self, path: str = DEFAULT_TOKEN_PATH) -> None:
        self.path = Path(path).expanduser()
        self.lock = asyncio.Lock()

    def load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ViorantError(
                "Viorant is not signed in; run `bub-speak-gate-viorant login`", code="not_signed_in"
            ) from None

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file)
        os.replace(tmp, self.path)

    async def access_token(self, http: httpx.AsyncClient, stale: str | None = None) -> str:
        """A valid token; ``stale`` is one the server rejected, refreshed unless another call already did."""
        async with self.lock:
            data = self.load()
            if data["access_token"] == stale or data.get("expires_at", 0) - 60 < time.time():
                data = await _refresh(http, data)
                self.save(data)
            return data["access_token"]


async def _token_request(
    http: httpx.AsyncClient, client: dict[str, Any], form: dict[str, str]
) -> dict[str, Any]:
    form = {**form, "client_id": client["client_id"], "resource": MCP_URL}
    if client.get("client_secret"):
        form["client_secret"] = client["client_secret"]
    response = await http.post(f"{ISSUER}/token", data=form)
    if response.status_code != 200:
        raise ViorantError(
            f"Viorant token endpoint returned {response.status_code}: {response.text[:200]}",
            code=f"token_http_{response.status_code}",
        )
    return response.json()


async def _refresh(http: httpx.AsyncClient, data: dict[str, Any]) -> dict[str, Any]:
    if not data.get("refresh_token"):
        raise ViorantError("Viorant token expired; run `bub-speak-gate-viorant login` again", code="expired")
    fresh = await _token_request(
        http, data, {"grant_type": "refresh_token", "refresh_token": data["refresh_token"]}
    )
    return {
        **data,
        "access_token": fresh["access_token"],
        # Refresh tokens may rotate; keep the old one only when no new one is issued.
        "refresh_token": fresh.get("refresh_token") or data["refresh_token"],
        "expires_at": _expiry(fresh),
    }


def _messages(response: httpx.Response) -> list[dict[str, Any]]:
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        found = []
        for event in response.text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
            if data:
                found.append(json.loads(data))
    else:
        found = [response.json()]
    return [m for item in found for m in (item if isinstance(item, list) else [item])]


class ViorantMCP:
    """One MCP session reused across calls; re-initialised when the server drops it."""

    def __init__(self, token_path: str = DEFAULT_TOKEN_PATH, timeout: float = 10) -> None:
        self.tokens = TokenStore(token_path)
        self.timeout = timeout
        self.http: httpx.AsyncClient | None = None
        self.session: str | None = None
        self.protocol = PROTOCOL_VERSION
        self.ids = itertools.count(1)
        self.init_lock = asyncio.Lock()

    async def aclose(self) -> None:
        if self.http is not None:
            await self.http.aclose()
            self.http = None

    async def _post(self, message: dict[str, Any], token: str) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol,
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        return await self.http.post(MCP_URL, json=message, headers=headers)

    async def _initialize(self, token: str) -> None:
        async with self.init_lock:
            if self.session is not None:
                return
            message = {
                "jsonrpc": "2.0",
                "id": next(self.ids),
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "bub-speak-gate", "version": "0.1"},
                },
            }
            response = await self._post(message, token)
            _check(response)
            result = self._result(response, message["id"])
            self.protocol = result.get("protocolVersion", PROTOCOL_VERSION)
            self.session = response.headers.get("mcp-session-id", "")
            notified = await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, token)
            _check(notified)

    @staticmethod
    def _result(response: httpx.Response, request_id: int) -> dict[str, Any]:
        for message in _messages(response):
            if message.get("id") == request_id:
                if "error" in message:
                    raise ViorantError(f"MCP error: {message['error']}", code="mcp_error")
                return message["result"]
        raise ViorantError("MCP response did not answer the request", code="no_response")

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.http is None:
            self.http = httpx.AsyncClient(timeout=self.timeout)
        token = await self.tokens.access_token(self.http)
        for attempt in range(2):
            try:
                if self.session is None:
                    await self._initialize(token)
                message = {"jsonrpc": "2.0", "id": next(self.ids), "method": method, "params": params}
                response = await self._post(message, token)
                if attempt == 0 and response.status_code == 404 and self.session:
                    self.session = None
                    continue
                _check(response)
                return self._result(response, message["id"])
            except _Unauthorized:
                if attempt:
                    break
                token = await self.tokens.access_token(self.http, stale=token)
        raise ViorantError(
            "Viorant rejected a refreshed token; run `bub-speak-gate-viorant login`", code="unauthorized"
        )

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self.request("tools/call", {"name": name, "arguments": arguments})
        texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
        if result.get("isError"):
            text = " ".join(texts)
            lowered = text.lower()
            code = (
                "rate_limited"
                if "limit" in lowered or "cap" in lowered
                else "low_balance"
                if "balance" in lowered or "top up" in lowered
                else "tool_error"
            )
            raise ViorantError(f"{name} failed: {text[:300]}", code=code)
        if isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        return json.loads(texts[0])


async def login(token_path: str) -> None:
    async with httpx.AsyncClient(timeout=30) as http:
        registered = await http.post(
            f"{ISSUER}/register",
            json={
                "client_name": "bub-speak-gate",
                "redirect_uris": [REDIRECT_URI],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        )
        if registered.status_code not in (200, 201):
            raise ViorantError(
                f"Client registration returned {registered.status_code}: {registered.text[:200]}"
            )
        client = {k: v for k, v in registered.json().items() if k in ("client_id", "client_secret")}
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        query = urlencode(
            {
                "response_type": "code",
                "client_id": client["client_id"],
                "redirect_uri": REDIRECT_URI,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
                "resource": MCP_URL,
            }
        )
        print("1. 在电脑浏览器打开下面的链接，用你的 Viorant 账号登录并授权：\n")
        print(f"{ISSUER}/authorize?{query}\n")
        print(f"2. 授权后浏览器会跳到 {REDIRECT_URI}... 并显示无法访问，这是正常的。")
        answer = (await asyncio.to_thread(input, "   把地址栏里的完整地址粘贴到这里，回车：")).strip()
        params = parse_qs(urlparse(answer).query)
        if params.get("state", [""])[0] != state:
            raise ViorantError("state 不匹配：请粘贴本次登录跳转后的地址")
        if "iss" in params and params["iss"][0] != ISSUER:
            raise ViorantError("issuer 不匹配")
        if "code" not in params:
            raise ViorantError(f"授权失败：{params.get('error', ['未知错误'])[0]}")
        token = await _token_request(
            http,
            client,
            {
                "grant_type": "authorization_code",
                "code": params["code"][0],
                "redirect_uri": REDIRECT_URI,
                "code_verifier": verifier,
            },
        )
    store = TokenStore(token_path)
    store.save(
        {
            **client,
            "access_token": token["access_token"],
            "refresh_token": token.get("refresh_token", ""),
            "expires_at": _expiry(token),
        }
    )
    print(f"登录成功，token 已保存到 {store.path}（权限 600）。")


async def list_tools(token_path: str) -> None:
    mcp = ViorantMCP(token_path)
    try:
        result = await mcp.request("tools/list", {})
    finally:
        await mcp.aclose()
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="bub-speak-gate-viorant", description="Viorant 托管的 Jev：登录与检查"
    )
    parser.add_argument("command", choices=["login", "tools"])
    parser.add_argument("--token-path", default=DEFAULT_TOKEN_PATH)
    args = parser.parse_args()
    try:
        asyncio.run((login if args.command == "login" else list_tools)(args.token_path))
    except ViorantError as exc:
        raise SystemExit(f"错误：{exc}") from None
