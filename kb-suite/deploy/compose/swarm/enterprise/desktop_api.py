"""Desktop routes on the native enterprise user backend."""
import hashlib
import json

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from . import desktop_mcp, desktop_model, enterprise_kb_suite, enterprise_model_ticket

_MAX_REDEEM_BODY_BYTES = 16 * 1024


def _local_context_key(routing, cluster, session_id):
    if not isinstance(session_id, str) or not enterprise_kb_suite.SESSION_ID.fullmatch(session_id):
        raise HTTPException(400, "Invalid desktop session")
    # Cloud sessions start with a tenant digest. Local tasks have no cloud session record.
    scope = [cluster, routing["group_id"], routing["bot_id"], routing["user_id"], session_id]
    return "desktop:" + hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def register(app, identity, authorize, gateway_origin, *, websocket_enabled):
    router = APIRouter(prefix="/desktop/v1")

    async def auth(method, path, body=None):
        try:
            result = await app.state.identity.request(
                method, f"{identity}/v1/auth/{path}", headers={"X-Jiuwen-Web-Surface": "user"},
                **({"json": body} if body is not None else {}),
            )
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Identity service unavailable") from exc
        if not result.is_success:
            status = result.status_code if result.status_code in (400, 401, 403, 429) else 503
            raise HTTPException(status, "Desktop login unavailable")
        # Native /idp refresh and logout accept the original identity refresh token.
        return Response(result.content, media_type=result.headers.get("content-type"),
                        headers={"Cache-Control": "no-store"})

    @router.get("/auth/public-key")
    async def public_key():
        return await auth("GET", "public_key")

    @router.post("/auth/redeem")
    async def redeem(request: Request):
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > _MAX_REDEEM_BODY_BYTES:
                raise HTTPException(413, "Desktop key payload too large")
        try:
            data = json.loads(chunks)
        except ValueError as exc:
            raise HTTPException(400, "Invalid desktop key") from exc
        key = data.get("key") if isinstance(data, dict) else None
        if not isinstance(key, str) or not 0 < len(key) <= 8192:
            raise HTTPException(400, "Invalid desktop key")
        return await auth("POST", "desktop-key", {"key": key})

    @router.post("/knowledge-context")
    async def knowledge_context(request: Request):
        routing, context, _ = await authorize(request)
        params = await enterprise_kb_suite.read_body(request)
        key = _local_context_key(routing, context["cluster_id"], params.get("session_id"))
        method = params.get("method")
        body = params.get("body")
        if method == "PUT":
            if not isinstance(body, dict) or set(body) != {"kbs"} or not isinstance(body["kbs"], list):
                raise HTTPException(400, "Invalid knowledge selection")
        elif method != "GET" or "body" in params:
            raise HTTPException(400, "Invalid knowledge context request")
        if set(params) - {"session_id", "method", "body"}:
            raise HTTPException(400, "Invalid knowledge context request")
        return await enterprise_kb_suite.knowledge(
            routing, method, f"/v1/sessions/{key}/knowledge-context", body=body, session=key,
        )

    @router.post("/chat/completions")
    async def completions(request: Request):
        routing, _, _ = await authorize(request)
        return await desktop_model.complete(request, routing, allow_selection=True, client=app.state.upstream)

    @router.post("/da/chat/completions")
    async def da_completions(request: Request):
        try:
            routing = enterprise_model_ticket.verify(request.headers.get("authorization", ""))
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(401, "Invalid model ticket") from exc
        return await desktop_model.complete(request, routing, client=app.state.upstream)

    async def tools(request, name=None):
        routing, _, target = await authorize(request)
        if not websocket_enabled:
            raise HTTPException(503, "Desktop tools require a WebSocket gateway")
        return await desktop_mcp.dispatch(request, routing, gateway_origin(target), name,
                                          authorization=request.headers.get("authorization"))

    @router.post("/skills")
    async def skills(request: Request):
        return await tools(request)

    @router.post("/connectors/{name}")
    async def connector(request: Request, name: str):
        if not desktop_mcp.NAME.fullmatch(name):
            raise HTTPException(404, "Unknown connector")
        return await tools(request, name)

    app.include_router(router)
