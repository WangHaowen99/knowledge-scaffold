# Tests intentionally inspect internal state and error paths.
# pylint: disable=protected-access
"""kb-onto plugin backend: contract paths only, with the service key and the user's delegation token.

Event streams reach the page frame by frame. Runs without Swarm: the SDK import is stubbed when Swarm is
not installed, Swarm's token endpoint and the three services are httpx mock transports. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import secrets
import sys
import types
from pathlib import Path
from typing import Any, Callable
from unittest import mock
from urllib.parse import quote

import httpx
import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "plugin" / "kb_onto"
KB_MANAGER_TRUST = Path(__file__).resolve().parents[2] / "swarm-kb-plugin" / "plugin" / "kb-manager" / "swarm_trust.py"
CLIENT_HOST = "192.0.2.10"  # NOSONAR(S1313) RFC 5737 documentation address
PRINCIPAL = secrets.token_urlsafe(24)  # stands for the principal token Swarm puts on a connection


def _sdk_stand_in() -> dict[str, types.ModuleType]:
    try:
        if importlib.util.find_spec("jiuwenswarm.extensions.sdk") is not None:
            return {}
    except ImportError:  # no jiuwenswarm at all
        pass
    sdk = types.ModuleType("jiuwenswarm.extensions.sdk")

    class Contribution:
        def __init__(self, **kwargs: Any) -> None:
            self.__dict__.update(kwargs)

    sdk.ApplicationPluginExtension = type("ApplicationPluginExtension", (), {})
    sdk.FrontendContribution = Contribution
    sdk.WebSocketRouteContribution = Contribution
    return {"jiuwenswarm": types.ModuleType("jiuwenswarm"),
            "jiuwenswarm.extensions": types.ModuleType("jiuwenswarm.extensions"), "jiuwenswarm.extensions.sdk": sdk}


@pytest.fixture(scope="module")
def ext() -> Any:
    spec = importlib.util.spec_from_file_location("kb_onto_extension", PLUGIN / "extension.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, _sdk_stand_in()):
        spec.loader.exec_module(module)
    return module


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def fake_token(aud: str, sub: str = "alice") -> str:
    """Shaped like Swarm's delegation token; the plugin only reads the claims of what Swarm returned."""
    claims = {"sub": sub, "name": "Alice", "roles": ["onto-admin"], "aud": aud, "exp": 2_000_000_000}
    return f"{_b64({'alg': 'EdDSA', 'typ': 'deleg+jwt'})}.{_b64(claims)}.c2ln"


class Swarm:
    """Swarm's token endpoint: signs for any audience unless told to refuse."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.asked: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append({**body, "principal": request.headers.get("X-Swarm-Principal")})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "参与者 plugin:kb-onto 已停用"}})
        return httpx.Response(200, json={"token": fake_token(body["audience"]), "expires_at": 2_000_000_000})


def answer(status: int, **kwargs: Any) -> Callable[[httpx.Request], httpx.Response]:
    """A route that answers every request the same way."""

    def route(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(status, **kwargs)

    return route


def events(*frames: tuple[int, str, dict]) -> Callable[[httpx.Request], httpx.Response]:
    """A route that answers with an event stream."""
    return answer(200, headers={"content-type": "text/event-stream"}, content=sse(*frames))


class Upstream:
    """The three services behind the plugin; ``routes`` maps (method, host, path) to a response factory."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str, str], Callable[[httpx.Request], httpx.Response]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get((request.method, request.url.host, request.url.path))
        if route is None:
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "没有这个接口"}})
        return route(request)


# service keys are made up when the tests run
KEYS = {name: secrets.token_urlsafe(16) for name in ("HUB", "DATA", "KBGW")}


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, host in (("HUB", "hub.example.org"), ("DATA", "data.example.org"), ("KBGW", "kbgw.example.org")):
        monkeypatch.setenv(f"KBONTO_{name}_URL", f"https://{host}")
        monkeypatch.setenv(f"KBONTO_{name}_KEY", KEYS[name])


@pytest.fixture()
def rig(ext: Any, env: None) -> Any:
    del env
    upstream, swarm = Upstream(), Swarm()
    forwarder = ext.forward.Forwarder(transport=httpx.MockTransport(upstream.handler),
                                      trust_transport=httpx.MockTransport(swarm.handler))
    return types.SimpleNamespace(upstream=upstream, swarm=swarm, forwarder=forwarder, ext=ext)


def call(rig: Any, params: dict, principal: str = PRINCIPAL) -> Any:
    return asyncio.run(rig.forwarder.request(principal, params))


# ---- paths -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("service, path", [
    ("hub", "/v1/packages"), ("hub", "/v1/packages/pkg_1/versions/1.3.0/files/objects/补水泵.md"),
    ("hub", "/v1/sessions/s1/context"), ("hub", "/v1/runs/run_1"), ("hub", "/v1/cards/crd_1/actions/publish"),
    ("hub", "/v1/evidence/ev_1"), ("hub", "/v1/agents"), ("hub", "/v1/shared-settings"),
    ("hub", "/v1/evaluations/e1/failures"), ("hub", "/v1/events"),
    ("data", "/v1/connector-types"), ("data", "/v1/connectors/con_1/schema"), ("data", "/v1/packages/p/mappings"),
    ("data", "/v1/jobs/j1"), ("data", "/v1/queries/q1"), ("kb", "/v1/kbs"), ("kb", "/v1/kbs/kb1/folders"),
    ("hub", "/v1/packages/p/versions/1.0.0/files/资料/一次网 规程.md"),
])
def test_contract_paths_pass(ext: Any, service: str, path: str) -> None:
    assert ext.forward.check_path(ext.forward.SERVICES[service], path) == path


@pytest.mark.parametrize("service, path, code", [
    ("hub", "/v1/connectors", "forbidden"),      # an onto-data path asked of onto-hub
    ("hub", "/v1/packagesX", "forbidden"),       # looks like a prefix, is not one
    ("hub", "/v2/packages", "forbidden"),
    ("hub", "/trust/v1/token", "forbidden"),
    ("data", "/v1/runs/r1", "forbidden"),
    ("kb", "/v1/documents/d1", "forbidden"),
    ("hub", "/v1/packages/../../admin", "bad_request"),
    ("hub", "/v1/packages/./x", "bad_request"),
    ("hub", "/v1/packages//x", "bad_request"),
    ("hub", "/v1/packages/", "bad_request"),
    ("hub", "/v1/packages/%2e%2e/x", "bad_request"),
    ("hub", "/v1/packages?limit=1", "bad_request"),
    ("hub", "/v1/packages#x", "bad_request"),
    ("hub", "/v1/packages\\x", "bad_request"),
    ("hub", "/v1/packages/a\nb", "bad_request"),
    ("hub", "v1/packages", "bad_request"),
    ("hub", "https://hub.example.org/v1/packages", "bad_request"),
    ("hub", 42, "bad_request"),
])
def test_other_paths_are_refused(ext: Any, service: str, path: Any, code: str) -> None:
    with pytest.raises(ext.RpcError) as err:
        ext.forward.check_path(ext.forward.SERVICES[service], path)
    assert err.value.code == code
    assert err.value.status == (403 if code == "forbidden" else 400)


def test_refused_paths_never_leave(rig: Any) -> None:
    for params in (
        {"service": "hub", "method": "GET", "path": "/v1/connectors"},
        {"service": "kb", "method": "POST", "path": "/v1/kbs"},           # kb-gateway is read-only here
        {"service": "kb", "method": "DELETE", "path": "/v1/kbs/kb1"},
        {"service": "other", "method": "GET", "path": "/v1/packages"},
        {"service": "hub", "method": "TRACE", "path": "/v1/packages"},
        {"service": "hub", "method": "GET", "path": "/v1/packages", "query": {"a b": "x"}},
        {"service": "hub", "method": "GET", "path": "/v1/packages", "query": {"q": {"nested": 1}}},
        {"service": "hub", "method": "PUT", "path": "/v1/packages/p", "if_match": "a\r\nX-Injected: 1"},
    ):
        with pytest.raises(rig.ext.RpcError):
            call(rig, params)
    assert rig.upstream.requests == [] and rig.swarm.asked == []


def test_stream_paths(ext: Any) -> None:
    hub, data = ext.forward.SERVICES["hub"], ext.forward.SERVICES["data"]
    for path in ("/v1/runs/r1/events", "/v1/runs/r1/cards/events", "/v1/events"):
        assert ext.forward.check_stream_path(hub, path) == path
    assert ext.forward.check_stream_path(data, "/v1/jobs/j1/events") == "/v1/jobs/j1/events"
    for service, path in ((hub, "/v1/runs/r1"), (hub, "/v1/packages"), (data, "/v1/runs/r1/events"),
                          (ext.forward.SERVICES["kb"], "/v1/kbs")):
        with pytest.raises(ext.RpcError) as err:
            ext.forward.check_stream_path(service, path)
        assert err.value.code == "forbidden"


# ---- forwarding ----------------------------------------------------------------------------------------------


def test_request_carries_key_token_query_body_and_if_match(rig: Any) -> None:
    def echo(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"echo": json.loads(request.content)},
                              headers={"etag": '"r7"', "x-internal": "kept-out"})

    rig.upstream.routes[("PUT", "hub.example.org", "/v1/sessions/s1/context")] = echo
    result = call(rig, {"service": "hub", "method": "put", "path": "/v1/sessions/s1/context",
                        "query": {"dry": True, "tag": ["a", "b"], "skip": None},
                        "body": {"kbs": [{"kb_id": "kb1", "name": "换热站运维知识库"}]}, "if_match": '"r6"'})
    assert result == {"status": 200, "body": {"echo": {"kbs": [{"kb_id": "kb1", "name": "换热站运维知识库"}]}},
                      "headers": {"etag": '"r7"', "content-type": "application/json"}}
    sent = rig.upstream.requests[-1]
    assert sent.headers["authorization"] == f"Bearer {KEYS['HUB']}"
    assert sent.headers["x-delegation-token"] == fake_token("onto-hub")
    assert sent.headers["if-match"] == '"r6"'
    assert sent.headers["content-type"] == "application/json"
    assert sent.url.params.multi_items() == [("dry", "true"), ("tag", "a"), ("tag", "b")]
    assert rig.swarm.asked == [{"audience": "onto-hub", "actor": "plugin:kb-onto",
                                "scope": "onto:read onto:write onto:manage", "principal": PRINCIPAL}]


def test_each_service_gets_its_own_key_and_audience(rig: Any) -> None:
    for (method, host, path) in (("GET", "data.example.org", "/v1/connectors"), ("GET", "kbgw.example.org", "/v1/kbs")):
        rig.upstream.routes[(method, host, path)] = answer(200, json={"items": []})
    call(rig, {"service": "data", "method": "GET", "path": "/v1/connectors"})
    call(rig, {"service": "kb", "method": "GET", "path": "/v1/kbs"})
    data_req, kb_req = rig.upstream.requests
    assert data_req.headers["authorization"] == f"Bearer {KEYS['DATA']}"
    assert data_req.headers["x-delegation-token"] == fake_token("onto-data")
    assert kb_req.headers["authorization"] == f"Bearer {KEYS['KBGW']}"
    assert kb_req.headers["x-delegation-token"] == fake_token("kb-gateway")
    assert [(a["audience"], a["scope"]) for a in rig.swarm.asked] == [
        ("onto-data", "data:read data:manage"), ("kb-gateway", "kb:read")]


def test_partial_deployment_uses_existing_read_only_key_with_user_delegation(rig: Any, monkeypatch) -> None:
    monkeypatch.delenv("KBONTO_KBGW_KEY")
    monkeypatch.setenv("KBS_MCP_KEY", KEYS["KBGW"])
    rig.upstream.routes[("GET", "kbgw.example.org", "/v1/kbs")] = answer(200, json={"items": []})
    assert call(rig, {"service": "kb", "path": "/v1/kbs"})["status"] == 200
    sent = rig.upstream.requests[-1]
    assert sent.headers["authorization"] == f"Bearer {KEYS['KBGW']}"
    assert sent.headers["x-delegation-token"] == fake_token("kb-gateway")


def test_tokens_are_cached_per_service(rig: Any) -> None:
    rig.upstream.routes[("GET", "hub.example.org", "/v1/packages")] = answer(200, json=[])
    for _ in range(3):
        call(rig, {"service": "hub", "method": "GET", "path": "/v1/packages"})
    assert len(rig.swarm.asked) == 1


def test_without_trust_only_the_key_goes(rig: Any) -> None:
    rig.upstream.routes[("GET", "hub.example.org", "/v1/packages")] = answer(200, json=[])
    assert call(rig, {"service": "hub", "path": "/v1/packages"}, principal="")["status"] == 200
    assert "x-delegation-token" not in rig.upstream.requests[-1].headers
    assert rig.swarm.asked == []


def test_trust_refusal_stops_the_call(rig: Any) -> None:
    rig.swarm.status = 403
    with pytest.raises(rig.ext.RpcError) as err:
        call(rig, {"service": "hub", "method": "GET", "path": "/v1/packages"})
    assert (err.value.code, err.value.status) == ("trust_refused", 403)
    assert "已停用" in err.value.message
    assert rig.upstream.requests == []  # no fallback to the service key alone


def test_upstream_errors_come_back_as_results(rig: Any) -> None:
    rig.upstream.routes[("POST", "hub.example.org", "/v1/cards/crd_1/actions/publish")] = (
        answer(403, json={"error": {"code": "forbidden", "message": "要 onto:write"}}))
    result = call(rig, {"service": "hub", "method": "POST", "path": "/v1/cards/crd_1/actions/publish", "body": {}})
    assert result["status"] == 403
    assert result["body"] == {"error": {"code": "forbidden", "message": "要 onto:write"}}


def test_text_and_binary_bodies(rig: Any) -> None:
    files = "/v1/packages/p/versions/1.0.0/files/objects/补水泵.md"
    rig.upstream.routes[("GET", "hub.example.org", files)] = answer(
        200, text="# 补水泵\n", headers=[(b"content-type", b"text/plain; charset=utf-8"),
                                         (b"x-entry-id", quote("object:补水泵").encode())])
    zip_path = "/v1/packages/p/versions/1.0.0/package.zip"
    rig.upstream.routes[("GET", "hub.example.org", zip_path)] = answer(
        200, content=b"PK\x03\x04", headers={"content-type": "application/zip", "x-package-digest": "sha256:00"})
    text = call(rig, {"service": "hub", "method": "GET", "path": files})
    assert text["body"] == "# 补水泵\n" and text["headers"]["x-entry-id"] == "object:补水泵"
    binary = call(rig, {"service": "hub", "method": "GET", "path": zip_path})
    assert binary["body"] == {"base64": base64.b64encode(b"PK\x03\x04").decode(), "content_type": "application/zip"}
    assert binary["headers"]["x-package-digest"] == "sha256:00"


def test_oversized_answer_is_refused(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rig.ext.forward, "MAX_RESPONSE", 10)
    rig.upstream.routes[("GET", "hub.example.org", "/v1/packages")] = answer(
        200, json={"items": ["x" * 50]})
    with pytest.raises(rig.ext.RpcError) as err:
        call(rig, {"service": "hub", "method": "GET", "path": "/v1/packages"})
    assert (err.value.code, err.value.status) == ("payload_too_large", 413)


def test_unreachable_and_unconfigured_services(ext: Any, env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    del env

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    forwarder = ext.forward.Forwarder(transport=httpx.MockTransport(down))
    with pytest.raises(ext.RpcError) as err:
        asyncio.run(forwarder.request("", {"service": "hub", "method": "GET", "path": "/v1/packages"}))
    assert (err.value.code, err.value.status) == ("unavailable", 503)
    monkeypatch.delenv("KBONTO_DATA_URL")
    with pytest.raises(ext.RpcError) as err:
        asyncio.run(forwarder.request("", {"service": "data", "method": "GET", "path": "/v1/connectors"}))
    assert (err.value.code, err.value.status) == ("unavailable", 503)
    assert "KBONTO_DATA_URL" in err.value.message


def test_whoami(rig: Any) -> None:
    assert asyncio.run(rig.forwarder.whoami(PRINCIPAL)) == {"user": "alice", "name": "Alice", "roles": ["onto-admin"]}
    assert asyncio.run(rig.forwarder.whoami("")) == {"user": "local", "name": "", "roles": []}


def test_error_of(ext: Any) -> None:
    locked = {"error": {"code": "conflict", "message": "版本已锁定"}}
    assert ext.forward.error_of(409, locked) == ("conflict", "版本已锁定")
    assert ext.forward.error_of(404, None) == ("not_found", "上游返回 404")
    assert ext.forward.error_of(502, "<html>") == ("unavailable", "上游返回 502")


# ---- RPC registration and responses -----------------------------------------------------------------------------


class Channel:
    def __init__(self) -> None:
        self.methods: dict[str, tuple[Any, bool]] = {}
        self.responses: list[dict] = []

    def register_method(self, name: str, handler: Any, local_only: bool = False) -> None:
        self.methods[name] = (handler, local_only)

    async def send_response(self, ws: Any, req_id: str, **kwargs: Any) -> None:
        del ws
        self.responses.append({"id": req_id, **kwargs})


def test_rpc_methods_and_answers(rig: Any) -> None:
    channel = Channel()
    plugin = rig.ext.KbOntoPlugin(rig.forwarder)
    plugin.bind_web_channel(channel, None)
    names = ("request", "knowledge_context", "whoami", "rsi_start", "rsi_status", "rsi_adopt", "settings", "agent_toggle")
    assert set(channel.methods) == {f"plugin.kb_onto.{name}" for name in names}
    assert all(local for _, local in channel.methods.values())
    rig.upstream.routes[("GET", "hub.example.org", "/v1/agents")] = answer(200, json=[])
    ws = types.SimpleNamespace(headers={"X-Swarm-Principal": PRINCIPAL})
    request, _ = channel.methods["plugin.kb_onto.request"]
    asyncio.run(request(ws, "r1", {"service": "hub", "method": "GET", "path": "/v1/agents"}, None))
    asyncio.run(request(ws, "r2", {"service": "hub", "method": "GET", "path": "/v1/connectors"}, None))
    whoami, _ = channel.methods["plugin.kb_onto.whoami"]
    asyncio.run(whoami(ws, "r3", None, None))
    ok, refused, me = channel.responses
    assert ok == {"id": "r1", "ok": True, "payload": {"status": 200, "body": [],
                                                      "headers": {"content-type": "application/json"}}}
    assert refused["ok"] is False and refused["code"] == "forbidden" and refused["payload"] == {"status": 403}
    assert me["payload"]["user"] == "alice"
    assert rig.upstream.requests[0].headers["x-delegation-token"] == fake_token("onto-hub")


def test_navigation_page(ext: Any) -> None:
    plugin = ext.KbOntoPlugin(object())
    (page,) = plugin.frontend_contributions()
    assert (page.nav_key, page.title, page.render_mode, page.entrypoint) == (
        "app:kb-onto", "本体包", "iframe", "manager/index.html")
    # the host sorts pages by (position, nav_key): 知识库 (20, app:kb-manager), 本体包, 知识求索 (21, app:da-analyst)
    order = sorted([(20, "app:kb-manager"), (21, "app:da-analyst"), (page.position, page.nav_key)])
    assert [key for _, key in order] == ["app:kb-manager", "app:kb-onto", "app:da-analyst"]
    (route,) = plugin.websocket_routes()
    assert route.path == "/ws/plugins/kb-onto"


def test_settings_rpc_supports_lightweight_switcher_without_changing_default(ext: Any) -> None:
    calls = []

    class Settings:
        async def view(self, principal, *, agents_only=False):
            calls.append(agents_only)
            return {"agents": []}

    plugin = ext.KbOntoPlugin(object())
    plugin._settings = Settings()
    for params in [{}, {"agents_only": True}, {"agents_only": "true"}]:
        assert asyncio.run(plugin._settings_view("synthetic-principal", params)) == {"agents": []}
    assert calls == [False, True, False]


def test_trust_module_matches_the_other_plugins() -> None:
    assert (PLUGIN / "swarm_trust.py").read_bytes() == KB_MANAGER_TRUST.read_bytes()


# ---- event streams ---------------------------------------------------------------------------------------------


def sse(*frames: tuple[int, str, dict]) -> bytes:
    text = ": heartbeat\n\n"
    for seq, event, data in frames:
        text += f"id: {seq}\nevent: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    return text.encode("utf-8")


class Socket:
    """A Starlette-like WebSocket: messages come from a queue, frames sent are recorded."""

    def __init__(self, channel: Any = None, principal: str = PRINCIPAL) -> None:
        app = types.SimpleNamespace(state=types.SimpleNamespace(web_channel=channel)) if channel else None
        self.scope = {"type": "websocket", "path": "/ws/plugins/kb-onto", "query_string": b"",
                      "client": (CLIENT_HOST, 50000), "app": app}
        self.headers = {"origin": "https://swarm.example.org", "X-Swarm-Principal": principal}
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.accepted = False
        self.closed: int | None = None

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000) -> None:
        self.closed = code

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def receive_text(self) -> str:
        msg = await self.inbox.get()
        if msg is None:
            raise RuntimeError("disconnected")
        return json.dumps(msg)

    async def wait_for(self, predicate: Callable[[dict], bool], timeout: float = 2.0) -> dict:
        async def poll() -> dict:
            while True:
                for frame in self.sent:
                    if predicate(frame):
                        return frame
                await asyncio.sleep(0.01)

        return await asyncio.wait_for(poll(), timeout)


def test_subscribe_forwards_events_then_end(rig: Any) -> None:
    path = "/v1/runs/run_1/cards/events"
    rig.upstream.routes[("GET", "hub.example.org", path)] = answer(
        200, headers={"content-type": "text/event-stream"},
        content=sse((4, "card", {"card_id": "crd_1", "rev": 2, "state": {"done": True}}),
                    (5, "card", {"card_id": "crd_2", "rev": 1, "state": {}})))
    plugin = rig.ext.KbOntoPlugin(rig.forwarder)

    async def scenario() -> Socket:
        socket = Socket()
        serving = asyncio.create_task(plugin.serve(socket))
        await socket.inbox.put({"type": "subscribe", "id": "s1", "service": "hub", "path": path, "after": 3})
        await socket.wait_for(lambda f: f["type"] == "end")
        await socket.inbox.put(None)
        await serving
        return socket

    socket = asyncio.run(scenario())
    assert socket.accepted
    assert socket.sent == [
        {"type": "event", "id": "s1", "seq": 4, "event": "card",
         "data": {"card_id": "crd_1", "rev": 2, "state": {"done": True}}},
        {"type": "event", "id": "s1", "seq": 5, "event": "card", "data": {"card_id": "crd_2", "rev": 1, "state": {}}},
        {"type": "end", "id": "s1"},
    ]
    sent = rig.upstream.requests[-1]
    assert sent.url.params["after"] == "3"
    assert sent.headers["accept"] == "text/event-stream"
    assert sent.headers["authorization"] == f"Bearer {KEYS['HUB']}"
    assert sent.headers["x-delegation-token"] == fake_token("onto-hub")


def test_subscribe_with_query(rig: Any) -> None:
    rig.upstream.routes[("GET", "hub.example.org", "/v1/events")] = answer(
        200, headers={"content-type": "text/event-stream"}, content=sse((1, "package.updated", {"id": "p1"})))
    session_frames: list[dict] = []

    async def send(frame: dict) -> None:
        session_frames.append(frame)

    async def scenario() -> None:
        session = rig.ext.StreamSession(rig.forwarder, "", send)
        await session.handle({"type": "subscribe", "id": "pk", "service": "hub", "path": "/v1/events",
                              "query": {"package": "p1", "after": 9}})
        while not session_frames or session_frames[-1]["type"] != "end":
            await asyncio.sleep(0.01)
        await session.close()

    asyncio.run(scenario())
    assert session_frames[0]["event"] == "package.updated"
    assert rig.upstream.requests[-1].url.params.multi_items() == [("package", "p1"), ("after", "9")]


def test_stream_errors_become_error_frames(rig: Any) -> None:
    frames: list[dict] = []

    async def send(frame: dict) -> None:
        frames.append(frame)

    async def scenario() -> None:
        session = rig.ext.StreamSession(rig.forwarder, PRINCIPAL, send)
        await session.handle({"type": "subscribe", "id": "a", "service": "hub", "path": "/v1/runs/r1"})
        await session.handle({"type": "subscribe", "id": "b", "service": "kb", "path": "/v1/kbs"})
        await session.handle({"type": "subscribe", "id": "c", "service": "hub", "path": "/v1/runs/gone/events",
                              "after": -1})
        await session.handle({"type": "subscribe", "id": "d", "service": "hub", "path": "/v1/runs/gone/events"})
        await session.handle({"type": "subscribe", "id": "../x", "service": "hub", "path": "/v1/events"})
        await session.handle({"type": "hello", "id": "e"})
        while len(frames) < 6:
            await asyncio.sleep(0.01)
        await session.close()

    asyncio.run(scenario())
    by_id = {frame["id"]: frame for frame in frames}
    assert by_id["a"]["code"] == "forbidden" and by_id["b"]["code"] == "forbidden"
    assert by_id["c"]["code"] == "bad_request"
    assert by_id["d"] == {"type": "error", "id": "d", "code": "not_found", "message": "没有这个接口"}
    assert by_id[None]["code"] == "bad_request" and by_id["e"]["code"] == "bad_request"
    assert [r.url.path for r in rig.upstream.requests] == ["/v1/runs/gone/events"]


def test_trust_refusal_on_a_stream(rig: Any) -> None:
    rig.swarm.status = 403
    frames: list[dict] = []

    async def send(frame: dict) -> None:
        frames.append(frame)

    async def scenario() -> None:
        session = rig.ext.StreamSession(rig.forwarder, PRINCIPAL, send)
        await session.handle({"type": "subscribe", "id": "s", "service": "hub", "path": "/v1/runs/r/events"})
        while not frames:
            await asyncio.sleep(0.01)
        await session.close()

    asyncio.run(scenario())
    assert frames[0]["code"] == "trust_refused"
    assert rig.upstream.requests == []


class SlowStream(httpx.AsyncByteStream):
    """An event stream that sends one event and then stays open until it is closed."""

    def __init__(self) -> None:
        self.closed = asyncio.Event()

    async def __aiter__(self) -> Any:
        yield sse((1, "state", {"state": "running"}))
        await asyncio.sleep(30)

    async def aclose(self) -> None:
        self.closed.set()


def test_unsubscribe_and_disconnect_cancel_streams(rig: Any) -> None:
    streams: list[SlowStream] = []

    def open_stream(request: httpx.Request) -> httpx.Response:
        del request
        streams.append(SlowStream())
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=streams[-1])

    rig.upstream.routes[("GET", "hub.example.org", "/v1/runs/r1/events")] = open_stream
    plugin = rig.ext.KbOntoPlugin(rig.forwarder)

    async def scenario() -> Socket:
        socket = Socket()
        serving = asyncio.create_task(plugin.serve(socket))
        for sub in ("x", "y"):
            await socket.inbox.put({"type": "subscribe", "id": sub, "service": "hub", "path": "/v1/runs/r1/events"})
            await socket.wait_for(lambda f, key=sub: f.get("id") == key and f["type"] == "event")
        await socket.inbox.put({"type": "unsubscribe", "id": "x"})
        await asyncio.wait_for(streams[0].closed.wait(), 2)
        await socket.inbox.put(None)
        await asyncio.wait_for(serving, 2)
        await asyncio.wait_for(streams[1].closed.wait(), 2)
        return socket

    socket = asyncio.run(scenario())
    assert not any(frame["type"] == "end" for frame in socket.sent)


def test_subscription_limit(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rig.ext, "MAX_SUBSCRIPTIONS", 1)
    rig.upstream.routes[("GET", "hub.example.org", "/v1/runs/r1/events")] = answer(
        200, headers={"content-type": "text/event-stream"}, stream=SlowStream())
    frames: list[dict] = []

    async def send(frame: dict) -> None:
        frames.append(frame)

    async def scenario() -> int:
        session = rig.ext.StreamSession(rig.forwarder, "", send)
        await session.handle({"type": "subscribe", "id": "one", "service": "hub", "path": "/v1/runs/r1/events"})
        await session.handle({"type": "subscribe", "id": "two", "service": "hub", "path": "/v1/runs/r1/events"})
        await session.handle({"type": "subscribe", "id": "one", "service": "hub", "path": "/v1/runs/r1/events"})
        active = session.active
        await session.close()
        return active

    assert asyncio.run(scenario()) == 1
    assert [f for f in frames if f["type"] == "error"] == [
        {"type": "error", "id": "two", "code": "bad_request", "message": "同时订阅的事件流不能超过 1 个"}]


def test_sse_reader(ext: Any) -> None:
    reader = ext.forward.SseReader()
    lines = [": ping", "id: 7", "event: output.delta", "data: {\"text\":", "data: \"你好\"}", "", "data: plain", ""]
    events = list(filter(None, map(reader.line, lines)))
    assert events == [{"seq": 7, "event": "output.delta", "data": {"text": "你好"}},
                      {"seq": None, "event": "message", "data": "plain"}]


@pytest.mark.parametrize("answer, allowed", [
    (None, True),
    (types.SimpleNamespace(success=True, user_id="u1"), True),
    (types.SimpleNamespace(success=False), False),
    (RuntimeError("login service down"), False),
])
def test_socket_follows_swarm_login(rig: Any, answer: Any, allowed: bool) -> None:
    class Login:
        async def authenticate_handshake(self, **kwargs: Any) -> Any:
            del kwargs
            if isinstance(answer, Exception):
                raise answer
            return answer

    socket = Socket(Login())
    socket.inbox.put_nowait(None)
    asyncio.run(rig.ext.KbOntoPlugin(rig.forwarder).serve(socket))
    assert socket.accepted is allowed and socket.closed == (None if allowed else 1008)


# Session knowledge choices are independent of the ontology services.
def test_knowledge_context_uses_gateway_without_ontology(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KBONTO_HUB_KEY")
    monkeypatch.delenv("KBONTO_HUB_URL")
    path = "/v1/sessions/session_demo/knowledge-context"
    context = {"agent": None, "kbs": [{"kb_id": "kb_demo", "name": "Synthetic knowledge"}],
               "package": None, "connectors": [], "locked": False}
    rig.upstream.routes[("PUT", "kbgw.example.org", path)] = answer(200, json=context)
    reply = asyncio.run(rig.forwarder.knowledge_context(PRINCIPAL, {
        "session_id": "session_demo", "method": "PUT", "body": {"kbs": context["kbs"]}}))
    assert reply["status"] == 200 and reply["body"] == context
    request = rig.upstream.requests[-1]
    assert request.url.path == path
    assert request.headers["authorization"] == f"Bearer {KEYS['KBGW']}"
    assert rig.swarm.asked[-1]["audience"] == "kb-gateway"
    assert rig.swarm.asked[-1]["scope"] == "kb:read"
    assert rig.swarm.asked[-1]["session"] == "session_demo"
    assert all(request.url.host != "hub.example.org" for request in rig.upstream.requests)


def test_context_trust_refusal_does_not_fall_back_to_a_bare_key(rig: Any) -> None:
    rig.swarm.status = 403
    with pytest.raises(rig.ext.RpcError) as error:
        asyncio.run(rig.forwarder.knowledge_context(PRINCIPAL, {"session_id": "session_demo"}))
    assert error.value.status == 403
    assert not rig.upstream.requests


@pytest.mark.parametrize("params", [
    {"session_id": "../demo"}, {"session_id": "session_demo", "method": "DELETE"},
    {"session_id": "session_demo", "method": "PUT", "body": {"kbs": [], "package": {"id": "p"}}},
])
def test_context_rpc_only_writes_knowledge_selection(rig: Any, params: dict) -> None:
    with pytest.raises(rig.ext.RpcError):
        asyncio.run(rig.forwarder.knowledge_context(PRINCIPAL, params))
    assert not rig.upstream.requests


def test_missing_gateway_context_keeps_authorized_legacy_knowledge_only(rig: Any) -> None:
    path = "/v1/sessions/session_demo/context"
    rig.upstream.routes[("GET", "hub.example.org", path)] = answer(200, json={
        "agent": None, "kbs": [{"kb_id": "kb_demo", "name": "Synthetic knowledge"},
                                {"kb_id": "unreadable", "name": "Synthetic other"}],
        "package": {"id": "pkg_demo"}, "connectors": [{"id": "connector_demo"}]})
    rig.upstream.routes[("GET", "kbgw.example.org", "/v1/kbs")] = answer(200, json={"items": [{"id": "kb_demo"}]})
    reply = asyncio.run(rig.forwarder.knowledge_context(PRINCIPAL, {"session_id": "session_demo"}))
    assert reply["status"] == 200
    assert reply["body"]["kbs"] == [{"kb_id": "kb_demo", "name": "Synthetic knowledge"}]
    assert reply["body"]["package"] is None and reply["body"]["connectors"] == []


def test_explicit_empty_context_never_resurrects_legacy_selections(rig: Any) -> None:
    context = {"agent": None, "kbs": [], "package": None, "connectors": [], "locked": False}
    rig.upstream.routes[("GET", "kbgw.example.org", "/v1/sessions/session_demo/knowledge-context")] = answer(200, json=context)
    reply = asyncio.run(rig.forwarder.knowledge_context(PRINCIPAL, {"session_id": "session_demo"}))
    assert reply["body"] == context
    assert len(rig.upstream.requests) == 1


def test_context_cannot_change_another_swarm_conversation(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def foreign_session(_session, _token):
        raise rig.ext.RpcError("forbidden", "Synthetic other owner", 403)
    monkeypatch.setattr(rig.ext.forward, "_assert_session_owner", foreign_session)
    with pytest.raises(rig.ext.RpcError) as error:
        asyncio.run(rig.forwarder.knowledge_context(PRINCIPAL, {
            "session_id": "session_demo", "method": "PUT", "body": {"kbs": []}}))
    assert error.value.status == 403
    assert not rig.upstream.requests
