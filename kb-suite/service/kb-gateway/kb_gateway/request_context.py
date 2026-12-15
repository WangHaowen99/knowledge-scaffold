import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import uuid4

from fastapi.routing import APIRoute
from starlette.datastructures import Headers, MutableHeaders

from .auth import Principal

REQUEST_ID = "x-request-id"
VALID_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", re.ASCII)
request_id = ContextVar[str | None]("request_id", default=None)
operation = ContextVar[str | None]("operation", default=None)
unauthenticated_recorded = ContextVar[bool]("unauthenticated_recorded", default=False)


@dataclass
class EnterpriseRequest:
    principal: Principal | None = None
    operation: str = ""
    kbs: set[str] = field(default_factory=set)
    cache_hit: bool = False
    tool_failure: str | None = None


enterprise_request = ContextVar[EnterpriseRequest | None]("enterprise_request", default=None)


def record_targets(*ids: str) -> None:
    entry = enterprise_request.get()
    if entry is not None:
        entry.kbs.update(ids)


def record_tool_failure(status: int) -> None:
    """DA and MCP can carry a rejection in a successful HTTP response."""
    entry = enterprise_request.get()
    if entry is not None:
        entry.tool_failure = "denied" if status in (401, 403, 404) else "error"


def user_scope() -> tuple[str, str]:
    entry = enterprise_request.get()
    if entry and entry.principal:
        user = entry.principal.user
        return user.tenant, user.user
    return "", ""


class RequestIdMiddleware:
    def __init__(self, app, *, gateway_state):
        self.app = app
        self.gateway_state = gateway_state

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied = Headers(scope=scope).getlist(REQUEST_ID)
        identifier = supplied[0] if len(supplied) == 1 and VALID_ID.fullmatch(supplied[0]) else uuid4().hex
        scope.setdefault("state", {})["request_id"] = identifier
        headers = MutableHeaders(raw=list(scope["headers"]))
        headers[REQUEST_ID] = identifier
        scope = {**scope, "headers": headers.raw}
        gateway = self.gateway_state()
        enterprise = gateway.authz.settings.enterprise
        entry = EnterpriseRequest() if enterprise else None
        context_token = enterprise_request.set(entry)
        status = 500

        async def send_response(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID] = identifier
                if enterprise:
                    MutableHeaders(scope=message)["cache-control"] = "private, no-store"
            await send(message)

        token = request_id.set(identifier)
        recorded_token = unauthenticated_recorded.set(False)
        try:
            await self.app(scope, receive, send_response)
        except BaseException:
            status = 500
            raise
        finally:
            enterprise_request.reset(context_token)
            unauthenticated_recorded.reset(recorded_token)
            request_id.reset(token)
            if entry is not None and (entry.principal or entry.operation):
                await gateway.audit.enterprise_event(gateway.authz, entry, identifier, status)


class OperationRoute(APIRoute):
    channel: str

    def get_route_handler(self):
        handler = super().get_route_handler()
        name = f"{self.channel}:{self.endpoint.__name__}"

        async def handle(request):
            token = operation.set(name)
            entry = enterprise_request.get()
            if entry is not None:
                entry.operation = name
                if "kb_id" in request.path_params:
                    record_targets(request.path_params["kb_id"])
            try:
                return await handler(request)
            finally:
                operation.reset(token)

        return handle


class RestRoute(OperationRoute):
    channel = "rest"


class DaRoute(OperationRoute):
    channel = "da"
