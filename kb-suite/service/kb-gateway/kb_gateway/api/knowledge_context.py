"""Session knowledge selection for native agents; ontology contexts stay in onto-hub."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .. import da_documents, ops
from ..access import READ
from ..auth import CAP_RETRIEVE, AuthError, Principal
from ..authz import META, RETRIEVE, AuthzNotFound
from ..config import get_settings
from ..deps import authorize, caller, state
from ..registry import UpstreamError, require
from ..request_context import RestRoute
from ..trust import DELEGATION_HEADER
from ..upload_sessions import normalize_folder

router = APIRouter(prefix="/v1/sessions", route_class=RestRoute)
SESSION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
KB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")
MAX_BODY = 64 * 1024
MAX_KBS = 50


def _text(value, limit: int, label: str) -> str:
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise AuthError(400, f"invalid {label}")
    return value


async def _owner(request: Request, session_id: str) -> tuple[Principal, str, str]:
    if not SESSION_ID.fullmatch(session_id):
        raise AuthError(400, "bad session id")
    principal = await caller(request, CAP_RETRIEVE, with_allowlist=False)
    if state().trust.enabled:
        # A DA tool binding is insufficient: the token must explicitly name this host session.
        if not request.headers.get(DELEGATION_HEADER) or principal.user is None:
            raise AuthError(401, "this call needs a delegation token")
        if principal.user.session != session_id:
            raise AuthError(403, "delegation token is for another session")
        return principal, principal.user.tenant, principal.user.user
    return principal, get_settings().tenant, "local"


def _refs(body) -> list[dict]:
    if not isinstance(body, dict) or set(body) != {"kbs"}:
        raise AuthError(400, "only kbs may be saved in a knowledge context")
    if not isinstance(body["kbs"], list) or len(body["kbs"]) > MAX_KBS:
        raise AuthError(400, f"kbs must be a list of at most {MAX_KBS} entries")
    refs, seen = [], set()
    for item in body["kbs"]:
        if not isinstance(item, dict) or set(item) - {"kb_id", "name", "folder"}:
            raise AuthError(400, "invalid knowledge reference")
        kb_id = item.get("kb_id")
        if not isinstance(kb_id, str) or not KB_ID.fullmatch(kb_id):
            raise AuthError(400, "invalid knowledge base id")
        if "name" in item:
            _text(item["name"], 500, "knowledge base name")
        ref = {"kb_id": kb_id}
        folder = item.get("folder")
        if folder is not None:
            if not isinstance(folder, dict) or set(folder) - {"path", "name", "documents"}:
                raise AuthError(400, "invalid folder reference")
            path = normalize_folder(_text(folder.get("path"), 2000, "folder path"))
            if not path:
                raise AuthError(400, "folder path must not be empty")
            if "name" in folder:
                _text(folder["name"], 500, "folder name")
            ref["folder"] = {"path": path, "name": path.rsplit("/", 1)[-1]}
            if "documents" in folder:
                count = folder["documents"]
                if type(count) is not int or not 0 <= count <= 2**31 - 1:
                    raise AuthError(400, "invalid folder document count")
                ref["folder"]["documents"] = count
        key = (kb_id, (ref.get("folder") or {}).get("path", ""))
        if key not in seen:
            refs.append(ref)
            seen.add(key)
    return refs


async def _canonical(principal: Principal, refs: list[dict], path: str, *, skip_missing: bool) -> list[dict]:
    result = []
    registry = state().registry
    for ref in refs:
        kb_id = ref["kb_id"]
        try:
            authorize(principal, kb_id, READ, path)
            backend = registry.route(kb_id)
            await ops.require_kb(registry, principal, kb_id, RETRIEVE if backend.enterprise_managed else META)
            require(backend)
            kb = await backend.json("GET", f"/v1/kbs/{kb_id}")
            if backend.enterprise:
                ops.check_kb(backend, kb, kb_id)
            if "folder" in ref and await da_documents.restricted(backend, principal, kb_id):
                # Rebuild saved folder choices after revocation, including their document counts.
                overview, _ = await da_documents.overview(backend, principal, kb_id, folders=True)
                folder = next((f for f in overview["items"] if f["path"] == ref["folder"]["path"]), None)
                if not folder:
                    raise AuthzNotFound()
                ref = {**ref, "folder": {**ref["folder"], "documents": folder["documents"]}}
        except AuthzNotFound:
            if skip_missing:
                continue
            raise
        except (AuthError, UpstreamError) as exc:
            if skip_missing and exc.status in (403, 404):
                continue
            raise
        name = _text(ops.library_name(principal, kb), 500, "knowledge base name")
        result.append({**ref, "name": name})
    return result


def _context(kbs: list[dict]) -> dict:
    return {"agent": None, "kbs": kbs, "package": None, "connectors": [], "locked": False}


@router.get("/{session_id}/knowledge-context")
async def get_context(session_id: str, request: Request) -> dict:
    principal, tenant, user = await _owner(request, session_id)
    refs = state().knowledge_contexts.get(session_id, tenant, user)
    if refs is None:
        raise AuthError(404, "knowledge context not found")
    return _context(await _canonical(principal, refs, request.url.path, skip_missing=True))


class TurnQuery(BaseModel):
    query: str = Field(max_length=16000)


@router.post("/{session_id}/knowledge-context")
async def turn_context(session_id: str, request: Request, body: TurnQuery) -> dict:
    """Return a fresh, bounded view for one engine turn, without editing the saved selection."""
    principal, tenant, user = await _owner(request, session_id)
    refs = state().knowledge_contexts.get(session_id, tenant, user)
    if refs is None:
        raise AuthError(404, "knowledge context not found")
    refs = await _canonical(principal, refs, request.url.path, skip_missing=True)
    result = _context(refs)
    if principal.user and refs:
        from .revisions import turn_revisions
        snapshot = await turn_revisions(principal, refs, body.query)
        if snapshot:
            result['revision_context'] = snapshot
    return result


@router.put("/{session_id}/knowledge-context")
async def put_context(session_id: str, request: Request) -> dict:
    principal, tenant, user = await _owner(request, session_id)
    # Check existing ownership before reading or resolving any submitted knowledge references.
    state().knowledge_contexts.get(session_id, tenant, user)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_BODY:
            raise AuthError(413, "knowledge context is too large")
    try:
        body = json.loads(data)
    except ValueError as exc:
        raise AuthError(400, "body must be JSON") from exc
    kbs = await _canonical(principal, _refs(body), request.url.path, skip_missing=False)
    state().knowledge_contexts.put(session_id, tenant, user, kbs)
    return _context(kbs)
