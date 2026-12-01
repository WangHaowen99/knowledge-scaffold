import re
from contextvars import ContextVar
from uuid import uuid4

from fastapi.routing import APIRoute
from starlette.datastructures import Headers, MutableHeaders

REQUEST_ID = "x-request-id"
VALID_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", re.ASCII)
request_id = ContextVar[str | None]("request_id", default=None)
operation = ContextVar[str | None]("operation", default=None)
unauthenticated_recorded = ContextVar[bool]("unauthenticated_recorded", default=False)


class RequestIdMiddleware:
    def __init__(self, app):
        self.app = app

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

        async def send_response(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID] = identifier
            await send(message)

        token = request_id.set(identifier)
        recorded_token = unauthenticated_recorded.set(False)
        try:
            await self.app(scope, receive, send_response)
        finally:
            unauthenticated_recorded.reset(recorded_token)
            request_id.reset(token)


class OperationRoute(APIRoute):
    channel: str

    def get_route_handler(self):
        handler = super().get_route_handler()
        name = f"{self.channel}:{self.endpoint.__name__}"

        async def handle(request):
            token = operation.set(name)
            try:
                return await handler(request)
            finally:
                operation.reset(token)

        return handle


class RestRoute(OperationRoute):
    channel = "rest"


class DaRoute(OperationRoute):
    channel = "da"
