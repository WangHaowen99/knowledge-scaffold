"""JiuwenSwarm application plugin kb-onto: ontology packages and their agents in Swarm.

What it adds to Swarm:

- the left-hand page 本体包 (an iframe of the manager app built into ``frontend/dist/manager``);
- the task-page pieces in ``frontend/index.tsx`` (agent switcher, knowledge-base and package pickers,
  conversation cards, evidence drawer), compiled into Swarm's web bundle;
- a backend that only forwards. The browser calls

  * ``plugin.kb_onto.request`` (host ``/ws``): one HTTP call to onto-hub, onto-data or kb-gateway;
  * ``plugin.kb_onto.whoami``: the user the services will see;
  * ``plugin.kb_onto.rsi_start``, ``rsi_status``, ``rsi_adopt``: RSI tasks in Swarm for a package (``rsi.py``);
  * the plugin's own socket ``/ws/plugins/kb-onto``: ``subscribe`` / ``unsubscribe`` server-sent event
    streams, each event sent on as ``{type: "event", id, seq, event, data}``.

Paths, keys and delegation tokens are handled in ``forward.py``. Nothing is stored here.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable

from jiuwenswarm.extensions.sdk import (
    ApplicationPluginExtension,
    FrontendContribution,
    WebSocketRouteContribution,
)

logger = logging.getLogger(__name__)


def _load_sibling(name: str) -> Any:
    """A module next to this file; loaded by path because the host imports extension.py on its own."""
    spec = importlib.util.spec_from_file_location(f"{__name__}_{name}", Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up there
    spec.loader.exec_module(module)
    return module


forward = _load_sibling("forward")
rsi = _load_sibling("rsi")
settings = _load_sibling("settings")
trust = forward.trust
RpcError = forward.RpcError

PLUGIN_ID = forward.PLUGIN_ID
RPC_PREFIX = "plugin.kb_onto."
WS_PATH = "/ws/plugins/kb-onto"
# after kb-manager (20, "app:kb-manager") and before da-analyst (21): the host sorts by (position, nav_key)
NAV_POSITION = 20
MAX_SUBSCRIPTIONS = 32
MAX_MESSAGE = 64 * 1024
_SUB_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

Send = Callable[[dict[str, Any]], Awaitable[None]]


async def authenticate_page(websocket: Any) -> bool:
    """Apply Swarm's login check to the plugin socket (Swarm checks only its own ``/ws``)."""
    scope = getattr(websocket, "scope", None) or {}
    channel = getattr(getattr(scope.get("app"), "state", None), "web_channel", None)
    authenticate = getattr(channel, "authenticate_handshake", None)
    if authenticate is None:
        return True
    client = scope.get("client") or ("", "")
    query = scope.get("query_string", b"").decode("latin-1")
    path = scope.get("path", "") + (f"?{query}" if query else "")
    try:
        result = await authenticate(
            path=path, headers=websocket.headers, remote=f"{client[0]}:{client[1]}" if client[0] else "", channel="web"
        )
        if result is None or bool(getattr(result, "success", True)):
            return True
    except Exception:  # noqa: BLE001 - a login check that fails refuses the connection
        logger.warning("[%s] handshake check failed", PLUGIN_ID, exc_info=True)
    await websocket.close(code=1008)
    return False


def _after(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RpcError("bad_request", "after 应为非负整数")
    return value


class StreamSession:
    """One page socket: its subscriptions, each a server-sent event stream forwarded frame by frame."""

    def __init__(self, forwarder: Any, principal: str, send: Send) -> None:
        self._forwarder = forwarder
        self._principal = principal
        self._send = send
        self._tasks: dict[str, asyncio.Task] = {}

    @property
    def active(self) -> int:
        return len(self._tasks)

    async def handle(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind, sub_id = msg.get("type"), msg.get("id")
        if not isinstance(sub_id, str) or not _SUB_ID.match(sub_id):
            await self._send({"type": "error", "id": None, "code": "bad_request", "message": "id 不合法"})
            return
        if kind == "unsubscribe":
            self._cancel(sub_id)
        elif kind == "subscribe":
            await self._subscribe(sub_id, msg)
        else:
            await self._send({"type": "error", "id": sub_id, "code": "bad_request", "message": "未知的消息类型"})

    async def _subscribe(self, sub_id: str, msg: dict[str, Any]) -> None:
        try:
            service = forward.service_of(msg.get("service"))
            path = forward.check_stream_path(service, msg.get("path"))
            query = forward.check_query(msg.get("query"))
            after = _after(msg.get("after"))
            self._cancel(sub_id)
            if len(self._tasks) >= MAX_SUBSCRIPTIONS:
                raise RpcError("bad_request", f"同时订阅的事件流不能超过 {MAX_SUBSCRIPTIONS} 个")
        except RpcError as exc:
            await self._send({"type": "error", "id": sub_id, "code": exc.code, "message": exc.message})
            return
        task = asyncio.create_task(self._pump(sub_id, service, path, after, query))
        self._tasks[sub_id] = task
        task.add_done_callback(lambda done, key=sub_id: self._forget(key, done))

    def _forget(self, sub_id: str, task: asyncio.Task) -> None:
        if self._tasks.get(sub_id) is task:
            del self._tasks[sub_id]

    def _cancel(self, sub_id: str) -> None:
        task = self._tasks.pop(sub_id, None)
        if task is not None:
            task.cancel()

    async def _pump(self, sub_id: str, service: Any, path: str, after: int | None,
                    query: list[tuple[str, str]]) -> None:
        try:
            async for event in self._forwarder.events(self._principal, service, path, after=after, query=query):
                await self._send({"type": "event", "id": sub_id, **event})
            await self._send({"type": "end", "id": sub_id})
        except RpcError as exc:
            await self._send({"type": "error", "id": sub_id, "code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001 - one broken stream must not take the socket down
            logger.exception("[%s] stream %s failed", PLUGIN_ID, path)
            with contextlib.suppress(Exception):
                await self._send({"type": "error", "id": sub_id, "code": "internal", "message": "事件流出错"})

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


class KbOntoPlugin(ApplicationPluginExtension):
    plugin_id = PLUGIN_ID

    def __init__(self, forwarder: Any = None, rsi_starter: Any = None) -> None:
        self._forwarder = forwarder or forward.Forwarder()
        self._rsi_runner = rsi_starter or rsi.RsiStarter()
        self._services: Any = None
        self._settings = settings.Settings(self._forwarder, rsi.SwarmHost(), self._agent_client)

    async def initialize(self, config: Any) -> None:
        del config

    async def shutdown(self) -> None:
        await self._forwarder.aclose()

    def frontend_contributions(self) -> tuple[FrontendContribution, ...]:
        return (
            FrontendContribution(
                id="kb-onto-page", nav_key=f"app:{PLUGIN_ID}", title="本体包",
                render_mode="iframe", entrypoint="manager/index.html", position=NAV_POSITION,
            ),
        )

    def websocket_routes(self) -> tuple[WebSocketRouteContribution, ...]:
        return (WebSocketRouteContribution(path=WS_PATH, endpoint=self.serve),)

    def bind_web_channel(self, channel: Any, services: Any) -> None:
        self._services = services
        channel.register_method(f"{RPC_PREFIX}request", self._handler(channel, self._request), local_only=True)
        channel.register_method(f"{RPC_PREFIX}knowledge_context", self._handler(channel, self._knowledge_context), local_only=True)
        channel.register_method(f"{RPC_PREFIX}whoami", self._handler(channel, self._whoami), local_only=True)
        channel.register_method(f"{RPC_PREFIX}rsi_start", self._handler(channel, self._rsi_start), local_only=True)
        channel.register_method(f"{RPC_PREFIX}rsi_status", self._handler(channel, self._rsi_status), local_only=True)
        channel.register_method(f"{RPC_PREFIX}rsi_adopt", self._handler(channel, self._rsi_adopt), local_only=True)
        channel.register_method(f"{RPC_PREFIX}settings", self._handler(channel, self._settings_view), local_only=True)
        channel.register_method(f"{RPC_PREFIX}agent_toggle", self._handler(channel, self._agent_toggle), local_only=True)

    async def _settings_view(self, principal: str, params: dict, session_id: Any = None) -> dict:
        return await self._settings.view(principal, agents_only=params.get("agents_only") is True)

    async def _agent_toggle(self, principal: str, params: dict, session_id: Any = None) -> dict:
        try:
            return await self._settings.toggle(principal, params)
        except ValueError as exc:
            raise RpcError("bad_request", str(exc)) from exc

    async def _request(self, principal: str, params: dict[str, Any], session_id: Any = None) -> dict[str, Any]:
        del session_id
        return await self._forwarder.request(principal, params)

    async def _knowledge_context(self, principal: str, params: dict[str, Any], session_id: Any = None) -> dict[str, Any]:
        return await self._forwarder.knowledge_context(principal, params)

    async def _whoami(self, principal: str, params: dict[str, Any], session_id: Any = None) -> dict[str, Any]:
        del params, session_id
        return await self._forwarder.whoami(principal)

    def _agent_client(self) -> Any:
        require = getattr(self._services, "require_agent_client", None)
        if require is None:
            return None
        try:
            return require()
        except RuntimeError:
            return None

    def _hub(self, principal: str) -> Any:
        """onto-hub for the RSI calls, as the signed-in user; a refusal comes back as an answer, not an error."""

        async def call(method: str, path: str, body: Any) -> dict[str, Any]:
            try:
                return await self._forwarder.request(principal, {"service": "hub", "method": method, "path": path,
                                                                 "body": body})
            except RpcError as exc:
                return {"status": exc.status, "body": {"error": {"code": exc.code, "message": exc.message}}}

        return call

    async def _rsi(self, principal: str, run: Callable[..., Awaitable[dict[str, Any]]], params: dict[str, Any],
                   session_id: Any, **extra: Any) -> dict[str, Any]:
        me = await self._forwarder.whoami(principal)
        user = me.get("user") if me.get("user") != "local" else None
        try:
            return await run(self._agent_client(), params, session_id=session_id or None, user_id=user, **extra)
        except rsi.RsiError as exc:
            raise RpcError(exc.code, exc.message, exc.status) from exc

    async def _rsi_start(self, principal: str, params: dict[str, Any], session_id: Any = None) -> dict[str, Any]:
        return await self._rsi(principal, self._rsi_runner.start, params, session_id, hub=self._hub(principal))

    async def _rsi_status(self, principal: str, params: dict[str, Any], session_id: Any = None) -> dict[str, Any]:
        return await self._rsi(principal, self._rsi_runner.status, params, session_id)

    async def _rsi_adopt(self, principal: str, params: dict[str, Any], session_id: Any = None) -> dict[str, Any]:
        return await self._rsi(principal, self._rsi_runner.adopt, params, session_id, hub=self._hub(principal))

    @staticmethod
    def _handler(channel: Any, call: Callable[..., Awaitable[dict[str, Any]]]) -> Any:
        async def handler(ws: Any, req_id: str, params: Any, session_id: Any) -> None:
            try:
                payload = await call(trust.principal_of(ws), params if isinstance(params, dict) else {},
                                     session_id=session_id)
            except RpcError as exc:
                await channel.send_response(ws, req_id, ok=False, payload={"status": exc.status},
                                            error=exc.message, code=exc.code)
                return
            except Exception:  # noqa: BLE001 - report to the page, keep the channel alive
                logger.exception("[%s] rpc failed", PLUGIN_ID)
                await channel.send_response(ws, req_id, ok=False, payload={"status": 500}, error="插件内部错误",
                                            code="internal")
                return
            await channel.send_response(ws, req_id, ok=True, payload=payload)

        return handler

    async def serve(self, websocket: Any) -> None:
        if not await authenticate_page(websocket):
            return
        await websocket.accept()
        lock = asyncio.Lock()
        gone = False

        async def send(frame: dict[str, Any]) -> None:
            if gone:
                return
            text = json.dumps(frame, ensure_ascii=False, default=str)
            async with lock:
                await websocket.send_text(text)

        session = StreamSession(self._forwarder, trust.principal_of(websocket), send)
        try:
            while True:
                text = await websocket.receive_text()
                if len(text) > MAX_MESSAGE:
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                await session.handle(msg)
        except Exception:  # noqa: BLE001 - the page went away
            logger.debug("[%s] page socket closed", PLUGIN_ID)
        finally:
            gone = True
            await session.close()


async def register_extensions(registry: Any) -> list[KbOntoPlugin]:
    plugin = KbOntoPlugin()
    registry.register_application_plugin(plugin)
    return [plugin]
