"""Process-wide gateway state and FastAPI dependencies.

Every call is authenticated twice when trust is on: the service key says which
program calls, the delegation token (or a bound DA session) says for whom.
``caller`` resolves both; ``on_kb``/``on_doc`` additionally check the user's
role on the knowledge base the path names (``access.py``).

With ``KBGW_AUTHZ_MODE=enforce`` the knowledge bases of ``authz: true`` backends
are governed by the permission service instead (``authz.py`` via ``ops``): the
delegation's user is the subject it judges and ``access.py`` stays out of them.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic, time
from typing import Mapping

from fastapi import Request

from . import media
from .access import MANAGE, READ, WRITE, AccessStore
from .audit import AuditLog
from .auth import CAP_INGEST, CAP_MANAGE, CAP_REPROCESS, CAP_RETRIEVE, AuthError, KeyRing, Principal, extract_token
from .authz import META, Authorization
from .config import get_settings
from .enterprise import EnterpriseStore
from .knowledge_context import KnowledgeContexts
from .mineru import Checks, Store
from .registry import Registry
from .request_context import enterprise_request, user_scope
from .revisions import Revisions
from .trust import DELEGATION_HEADER, Delegation, Trust
from .upload_sessions import UploadSessions

ACTION_OF = {CAP_RETRIEVE: READ, CAP_INGEST: WRITE, CAP_REPROCESS: WRITE, CAP_MANAGE: MANAGE}
ACTION_WORDS = {READ: "查看", WRITE: "修改", MANAGE: "管理"}
ID_CACHE_SIZE = 20000


class _Lru(OrderedDict):
    def put(self, key: str | tuple, value: str) -> None:
        self[key] = value
        self.move_to_end(key)
        while len(self) > ID_CACHE_SIZE:
            self.popitem(last=False)


class UploadScopes:
    def __init__(self) -> None:
        self._uploads: OrderedDict[tuple, tuple[str, float]] = OrderedDict()

    def remember(self, upload_id: str, kb_id: str) -> None:
        key = (*user_scope(), upload_id)
        self._uploads[key] = (kb_id, monotonic() + 86400)
        self._uploads.move_to_end(key)
        if len(self._uploads) > 10000:
            self._uploads.popitem(last=False)

    def lookup(self, upload_id: str) -> str | None:
        entry = self._uploads.get((*user_scope(), upload_id))
        return entry[0] if entry and entry[1] > monotonic() else None

    def forget(self, upload_id: str) -> None:
        self._uploads.pop((*user_scope(), upload_id), None)


@dataclass
class State:
    registry: Registry
    keys: KeyRing
    mineru: Store = field(default_factory=lambda: Store(get_settings().state_dir))
    mineru_checks: Checks = field(default_factory=lambda: Checks(get_settings().state_dir))
    media: media.Store = field(default_factory=lambda: media.Store(get_settings().state_dir))
    authz: Authorization = field(default_factory=lambda: Authorization(get_settings()))
    upload_scopes: UploadScopes = field(default_factory=UploadScopes)
    trust: Trust = field(default_factory=Trust)
    access: AccessStore | None = None
    audit: AuditLog | None = None
    revisions: Revisions | None = None
    knowledge_contexts: KnowledgeContexts | None = None
    # document, chunk and upload id -> knowledge base, learnt from the backends' own answers
    owners: _Lru = field(default_factory=_Lru)
    uploads: UploadSessions = field(default_factory=UploadSessions)

    def __post_init__(self) -> None:
        if self.authz.settings.enterprise:
            settings = self.authz.settings
            directory = Path(settings.state_dir)
            self.authz.prefixes = self.registry.enterprise_only()
            self.authz.store = EnterpriseStore(settings.state_dir)
            self.knowledge_contexts = KnowledgeContexts(directory / "enterprise-contexts.db")
            self.audit = AuditLog(directory / "enterprise-audit.jsonl")
            self.trust.require_qualified_binding = True
        else:
            settings = get_settings()
            directory = Path(settings.state_dir)
            if self.access is None:
                self.access = AccessStore(directory / "access.db", settings.legacy_tenant or settings.tenant)
            self.knowledge_contexts = self.knowledge_contexts or KnowledgeContexts(directory / "knowledge-contexts.db")
            self.audit = self.audit or AuditLog(directory / "audit.jsonl")
        self.revisions = self.revisions or Revisions(directory / "revisions.db")

    async def all_kb_ids(self) -> list[str]:
        """Use the same backend snapshots as the menu, before filtering by user."""
        from . import ops

        items, _ = await ops.list_kbs(self.registry)
        return [item["id"] for item in items]


_state: State | None = None


def set_state(new_state: State | None) -> None:
    global _state
    _state = new_state


def state() -> State:
    if _state is None:
        raise RuntimeError("kb-gateway is not started")
    return _state


def registry() -> Registry:
    return state().registry


async def _enterprise_principal(current: State, principal: Principal, headers: Mapping[str, str],
                                user: Delegation | None, with_allowlist: bool) -> Principal:
    sid = headers.get("x-session-id")
    from_binding = not headers.get(DELEGATION_HEADER)
    if from_binding and sid and principal.name in current.trust.binding_keys:
        user = current.authz.store.binding(sid)
    if not user or time() >= min(user.expires_at, user.grant_until):
        raise AuthError(401, "valid enterprise delegation required")
    # Deployment roles and personal groups grant no enterprise content or settings access.
    user = replace(user, groups=(), roles=())
    principal = replace(
        principal, user=user, end_user=user.user, capabilities=principal.capabilities & user.capabilities
    )
    current.authz.identity(principal)
    entry = enterprise_request.get()
    if entry is not None:
        entry.principal = principal
        entry.cache_hit = from_binding
    if from_binding:
        if not user.engine_binding or not sid or sid != user.session:
            raise AuthError(401, "qualified engine delegation required")
    # DA also sends a runtime routing key. Only the prefix of the signed engine sid can stand for it.
    tenant = headers.get("x-tenant-id", user.tenant)
    runtime = user.engine_binding and sid == user.session and tenant and user.session.startswith(tenant + ":")
    invalid_tenant = tenant == "__none__" or (tenant != user.tenant and not runtime)
    if invalid_tenant or headers.get("x-group-id", user.tenant) != user.tenant:
        raise AuthError(403, "conflicting enterprise context")
    if headers.get(current.authz.settings.user_token_header.lower()) is not None:
        raise AuthError(401, "enterprise calls require a single delegated identity")
    session = await current.authz.enterprise_post("session", principal)
    if current.authz.settings.manual_enabled and current.authz.settings.authz_mode == "enforce":
        manual_id = session.json().get("manual_id") if session.content else None
        if isinstance(manual_id, str) and manual_id.startswith("dap_"):
            principal = replace(principal, manual_id=manual_id)
    if with_allowlist:
        allowed = await current.authz.list_ids(principal, META)
        principal = replace(principal, kb_allowlist=tuple(sorted(allowed or ())), restricted=True)
    return principal


async def resolve(headers: Mapping[str, str], *, with_allowlist: bool = True) -> Principal:
    """Service key, then the user the call is made for; a user narrows capabilities and knowledge bases."""
    current = state()
    principal = current.keys.authenticate(extract_token(headers))
    if current.authz.settings.enterprise:
        if not current.trust.enabled or current.trust.verifier is None:
            raise AuthError(401, "enterprise delegation verification required")
        token = headers.get(DELEGATION_HEADER)
        user = await current.trust.verifier.verify(token, enterprise=True) if token else None
        return await _enterprise_principal(current, principal, headers, user, with_allowlist)
    if current.authz.settings.authz_mode != "off":
        user_header = headers.get(current.authz.settings.user_token_header.lower())
        if user_header is not None:
            principal = replace(principal, end_user=await current.authz.user(user_header))
    user = await current.trust.delegation(principal.name, headers)
    if user is None:
        if current.trust.user_required(principal.name):
            # fail closed: nobody to act for, so no knowledge base and nothing to change
            return replace(principal, capabilities=principal.capabilities & {CAP_RETRIEVE}, kb_allowlist=(),
                           restricted=True)
        return principal
    if current.authz.settings.authz_mode != "off":
        # the permission service judges the user the delegation names (its sub is the platform user name)
        if principal.end_user is not None and principal.end_user != user.user:
            raise AuthError(401, "X-End-User-Token and X-Delegation-Token name different users")
        principal = replace(principal, end_user=user.user)
    readable: tuple[str, ...] = ()
    if with_allowlist:
        kb_ids = await current.all_kb_ids()
        governed_ids = [kb for kb in kb_ids if governed(kb)]
        local_ids = [kb for kb in kb_ids if kb not in governed_ids]
        allowed = list(governed_ids)
        for kb, access in current.access.get_many(local_ids).items():
            if access.allows(user, READ):
                allowed.append(kb)
        readable = tuple(allowed)
    return replace(principal, capabilities=principal.capabilities & user.capabilities,
                   kb_allowlist=readable, restricted=True, user=user)


async def authenticate(headers: Mapping[str, str], capability: str) -> Principal:
    principal = await resolve(headers)
    principal.require(capability)
    return principal


async def caller(request: Request, capability: str, *, with_allowlist: bool = True) -> Principal:
    principal = request.scope.get("kbgw.principal")
    has_allowlist = bool(request.scope.get("kbgw.principal_allowlist"))
    if principal is None or (with_allowlist and not has_allowlist):
        principal = await resolve(request.headers, with_allowlist=with_allowlist)
        request.scope["kbgw.principal"] = principal
        request.scope["kbgw.principal_allowlist"] = with_allowlist
    try:
        principal.require(capability)
    except AuthError:
        state().audit.write(principal.user, principal.name, capability, request.url.path, "denied")
        raise
    return principal


def need(capability: str, *, with_allowlist: bool = True):
    async def dependency(request: Request) -> Principal:
        return await caller(request, capability, with_allowlist=with_allowlist)

    return dependency


def governed(item_id: str) -> bool:
    """True when the permission service, not ``access.py``, decides on this knowledge base, document or job."""
    return state().authz.enforcing and registry().route(item_id).config.authz


def authorize(principal: Principal, kb_id: str, action: str, path: str = "") -> None:
    """The user's role on ``kb_id`` must cover ``action``; a bare service key keeps its old reach."""
    user = principal.user
    if user is None:
        if principal.scoped and kb_id not in principal.kb_allowlist:
            raise AuthError(403, "这个调用没有代表任何用户，不能访问知识库")
        return
    if governed(kb_id):
        # every route that calls this also asks the permission service (ops.require_kb and friends)
        return
    current = state()
    allowed = current.access.get(kb_id).allows(user, action)
    if action != READ or not allowed:
        current.audit.write(user, principal.name, action, kb_id, "allowed" if allowed else "denied", path=path)
    if not allowed:
        raise AuthError(403, f"没有{ACTION_WORDS[action]}这个知识库的权限")


def on_kb(capability: str):
    """For routes with ``{kb_id}``: the capability, then the user's role on that knowledge base."""

    async def dependency(kb_id: str, request: Request) -> Principal:
        principal = await caller(request, capability, with_allowlist=False)
        authorize(principal, kb_id, ACTION_OF[capability], request.url.path)
        return principal

    return dependency


async def kb_of_document(doc_id: str) -> str:
    owners = state().owners
    if not state().authz.settings.enterprise and doc_id in owners:
        return owners[doc_id]
    from . import ops

    doc = await ops.get_document(registry(), doc_id)
    if not doc or not doc.get("kb_id"):
        raise AuthError(404, "document not found")
    if not state().authz.settings.enterprise:
        owners.put(doc_id, str(doc["kb_id"]))
    return str(doc["kb_id"])


def on_doc(capability: str):
    """For routes with ``{doc_id}``: the document's knowledge base decides."""

    async def dependency(doc_id: str, request: Request) -> Principal:
        principal = await caller(request, capability, with_allowlist=False)
        if principal.user is not None and governed(doc_id):
            return principal
        if principal.user is not None or principal.scoped:
            authorize(principal, await kb_of_document(doc_id), ACTION_OF[capability], request.url.path)
        return principal

    return dependency


def _owner_key(kind: str, item_id: str) -> tuple:
    return (*user_scope(), kind, item_id)


def remember(kind: str, item_id: str, kb_id: str) -> None:
    """Chunk and upload ids carry no knowledge base: remember it from the answer that handed the id out."""
    if item_id and kb_id:
        state().owners.put(_owner_key(kind, item_id), kb_id)


def known_kb(kind: str, item_id: str) -> str | None:
    return state().owners.get(_owner_key(kind, item_id))
