import json
import time

import httpx
import pytest

from bub_speak_gate.config import SpeakGateConfig
from bub_speak_gate.jev import RELEVANCE_CRITERIA, SPEAK_CRITERIA, ViorantJevClient, jev_client
from bub_speak_gate.viorant import MCP_URL, TokenStore, ViorantError


class FakeViorant:
    def __init__(self, *, valid_token="fresh", sessions=("s1",), status="ok"):
        self.valid_token = valid_token
        self.sessions = list(sessions)
        self.live = set()
        self.status = status
        self.calls = []
        self.refreshes = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            self.refreshes.append(dict(httpx.QueryParams(request.content.decode())))
            fresh = {"access_token": "fresh", "refresh_token": "r2", "expires_in": 3600}
            return httpx.Response(200, json=fresh)
        assert str(request.url) == MCP_URL
        if request.headers["authorization"] != f"Bearer {self.valid_token}":
            return httpx.Response(401)
        message = json.loads(request.content)
        if message["method"] == "initialize":
            session = self.sessions.pop(0)
            self.live.add(session)
            body = {"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2025-06-18"}}
            return httpx.Response(
                200,
                text=f"event: message\r\ndata: {json.dumps(body)}\r\n\r\n",
                headers={"content-type": "text/event-stream", "mcp-session-id": session},
            )
        if request.headers.get("mcp-session-id") not in self.live:
            return httpx.Response(404)
        if message["method"] == "notifications/initialized":
            return httpx.Response(202)
        args = message["params"]["arguments"]
        self.calls.append((message["params"]["name"], args))
        usage = {"input_tokens": 300, "output_tokens": 20}
        if message["params"]["name"] == "jev_choice":
            answer = {"choice": "silent", "probabilities": {"reply": 0.1, "silent": 0.9}, "confidence": 0.85}
        else:
            answer = {"score": 1.5, "confidence": 0.7}
        answer |= {"tool": message["params"]["name"], "model": "typesafe-ai/jev", "status": self.status}
        answer["usage"] = usage
        result = {"content": [{"type": "text", "text": json.dumps(answer)}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})


def token(access):
    expires_at = time.time() + 3600
    return {"client_id": "c1", "access_token": access, "refresh_token": "r1", "expires_at": expires_at}


def make_client(tmp_path, server, token_data, **settings):
    config = SpeakGateConfig(
        jev_backend="viorant", viorant_token_path=str(tmp_path / "token.json"), **settings
    )
    TokenStore(config.viorant_token_path).save(token_data)
    client = jev_client(config)
    assert isinstance(client, ViorantJevClient)
    client.mcp.http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return client, config


async def test_viorant_decide_refreshes_rejected_token(tmp_path):
    server = FakeViorant()
    client, config = make_client(tmp_path, server, token("stale"))
    verdict = await client.decide({"persona": "friend", "recent_messages": []}, config)
    await client.aclose()

    assert (verdict.choice, verdict.confidence, verdict.score) == ("silent", 0.85, 3.0)
    assert verdict.usage == {"input_tokens": 600, "output_tokens": 40}
    assert {name for name, _ in server.calls} == {"jev_choice", "jev_score"}
    assert dict(server.calls)["jev_choice"]["criteria"] == SPEAK_CRITERIA
    assert dict(server.calls)["jev_score"]["criteria"] == RELEVANCE_CRITERIA
    # Both concurrent calls saw the stale token, but the refresh token is spent once.
    assert [r["refresh_token"] for r in server.refreshes] == ["r1"]
    assert server.refreshes[0]["resource"] == MCP_URL
    saved = TokenStore(config.viorant_token_path).load()
    assert (saved["access_token"], saved["refresh_token"], saved["client_id"]) == ("fresh", "r2", "c1")


async def test_viorant_reinitialises_dropped_session(tmp_path):
    server = FakeViorant(sessions=("s1", "s2"))
    client, config = make_client(tmp_path, server, token("fresh"))
    await client.mcp.call_tool("jev_choice", {})
    server.live.clear()
    await client.mcp.call_tool("jev_choice", {})
    await client.aclose()
    assert client.mcp.session == "s2" and not server.refreshes


async def test_viorant_tool_failure_and_missing_login(tmp_path):
    server = FakeViorant(status="error")
    client, config = make_client(tmp_path, server, token("fresh"))
    with pytest.raises(ViorantError, match="status") as error:
        await client.decide({}, config)
    assert error.value.code == "status_error"
    (tmp_path / "token.json").unlink()
    client.mcp.session = None
    with pytest.raises(ViorantError, match="login"):
        await client.decide({}, config)
    await client.aclose()


async def test_viorant_relevance_off_asks_only_choice(tmp_path):
    server = FakeViorant()
    client, config = make_client(tmp_path, server, token("fresh"), jev_relevance=False)
    verdict = await client.decide({}, config)
    await client.aclose()
    assert [name for name, _ in server.calls] == ["jev_choice"]
    assert (verdict.choice, verdict.score, verdict.usage["input_tokens"]) == ("silent", None, 300)


async def test_viorant_status_code_is_a_safe_slug(tmp_path):
    server = FakeViorant(status="Insufficient credits: <secret>")
    client, config = make_client(tmp_path, server, token("fresh"), jev_relevance=False)
    with pytest.raises(ViorantError) as error:
        await client.decide({}, config)
    await client.aclose()
    assert error.value.code == "status_insufficient_credits_secret"
