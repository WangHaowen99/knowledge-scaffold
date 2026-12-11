"""Sharing, session binding and the decision log (contract ``swarm-trust/v1``, gateway part).

    GET  /v1/kbs/{kb_id}/access        who may do what (any reader)
    PUT  /v1/kbs/{kb_id}/access        change sharing (owner; a new owner: kb-admin)
    PUT  /v1/trust/sessions/{id}       bind a DA session to the token's user (the DA provider, every turn)
    DELETE /v1/trust/sessions/{id}
    GET  /v1/audit?trace=&user=        the decision log of the caller's tenant (kb-admin)
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from .. import ops
from ..access import MANAGE
from ..auth import CAP_RETRIEVE, AuthError, Principal
from ..authz import META
from ..deps import authorize, caller, governed, need, on_kb, registry, state

router = APIRouter(prefix="/v1")
_SESSION_RE = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")


def _user(principal: Principal):
    if principal.user is None:
        raise AuthError(401, "this call needs a delegation token (a signed-in user)")
    return principal.user


@router.get("/kbs/{kb_id}/access")
async def get_access(kb_id: str, principal: Principal = Depends(on_kb(CAP_RETRIEVE))) -> dict:
    if governed(kb_id):
        await ops.require_kb(registry(), principal, kb_id, META)
        return {"kb_id": kb_id, "managed_by": "authz", "role": None}
    access = state().access.get(kb_id)
    out = access.as_dict()
    if principal.user is not None:
        out["role"] = access.role_of(principal.user)
    return out


@router.put("/kbs/{kb_id}/access")
async def put_access(kb_id: str, request: Request) -> dict:
    principal = await caller(request, CAP_RETRIEVE)
    user = _user(principal)
    if governed(kb_id):
        raise AuthError(409, "这个知识库的权限在知识后端（如 WeKnora）里维护，请到后端界面或权限控制面修改")
    authorize(principal, kb_id, MANAGE, request.url.path)
    access = state().access.update(kb_id, user, await request.json())
    state().audit.write(user, principal.name, "share", kb_id, "allowed",
                        tenant_read=access.tenant_read, members=len(access.members), owner=access.owner or None)
    return {**access.as_dict(), "role": access.role_of(user)}


@router.put("/trust/sessions/{session_id}")
async def bind_session(session_id: str, principal: Principal = Depends(need(CAP_RETRIEVE))) -> dict:
    """The DA provider says: DA's session ``session_id`` works for the user of this token."""
    if not _SESSION_RE.match(session_id):
        raise AuthError(400, "bad session id")
    user = _user(principal)
    if state().trust.require_qualified_binding and (not user.engine_binding or user.session != session_id):
        raise AuthError(403, "an engine delegation for this exact session is required")
    until = state().trust.bindings.bind(session_id, user)
    state().audit.write(user, principal.name, "bind", session_id, "allowed", until=int(until))
    return {"session_id": session_id, "user": user.user, "until": int(until)}


@router.delete("/trust/sessions/{session_id}", status_code=204)
async def unbind_session(session_id: str, principal: Principal = Depends(need(CAP_RETRIEVE))) -> Response:
    bound = state().trust.bindings.get(session_id)
    user = _user(principal)
    if bound is not None and (bound.user != user.user or bound.tenant != user.tenant):
        raise AuthError(403, "this session is bound to another user")
    state().trust.bindings.unbind(session_id)
    return Response(status_code=204)


@router.get("/audit")
async def audit(trace: str = "", user: str = "", limit: int = Query(200, ge=1, le=1000),
                principal: Principal = Depends(need(CAP_RETRIEVE))) -> dict:
    me = _user(principal)
    if not me.is_admin() and user != me.user:
        # everyone may read their own trail; the whole tenant's is for kb-admins
        if user:
            raise AuthError(403, "只有知识库管理员可以查看别人的记录")
        user = me.user
    return {"items": state().audit.query(tenant=me.tenant, trace=trace, user=user, limit=limit)}

