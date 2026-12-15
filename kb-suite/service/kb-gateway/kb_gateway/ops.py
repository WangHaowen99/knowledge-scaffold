"""Knowledge operations over the registered backends, shared by the management API, DA tools and MCP."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any, NamedTuple

from .auth import Principal
from .authz import (
    END_USER_TOKEN_REQUIRED_CODE,
    END_USER_TOKEN_REQUIRED_MESSAGE,
    META,
    RETRIEVE,
    VIEW,
    WRITE_ACTIONS,
    Authorization,
    AuthzNotFound,
    EndUserTokenRequired,
)
from .config import get_settings
from .revisions import apply_to_hits, describe
from .deps import state
from .registry import Backend, Registry, UpstreamError, require

logger = logging.getLogger(__name__)

RRF_K = 60
# contract caps (POST /v1/search, POST /v1/grep, GET .../structure); callers clamp before forwarding
SEARCH_MAX_TOP_K = 50
GREP_MAX_RESULTS = 200
GREP_MAX_LINES_PER_DOC = 100
STRUCTURE_MAX_CHARS = 200000


def annotate_kb(kb: dict, backend: Backend) -> dict:
    return {**kb, "backend": backend.ref(), "features": sorted(backend.features)}


def failure(backend: Backend, exc: BaseException) -> dict:
    """A backend's failed part of a call: its ref, a readable message and the error code."""

    if isinstance(exc, UpstreamError):
        return {**backend.ref(), "error": exc.message, "code": exc.code}
    return {**backend.ref(), "error": str(exc), "code": "backend_error"}


def _unlisted(
    backend: Backend,
    error: str | None,
    *,
    code: str | None = None,
    hide_kbs: bool = False,
) -> dict:
    # id_prefix and the knowledge bases last listed there let a page keep a selection made on this backend
    out = {
        **backend.ref(),
        "error": error,
        "id_prefix": backend.config.id_prefix,
        "knowledge_bases": [] if hide_kbs else [
            {"id": kb_id, "name": name} for kb_id, name in backend.kb_names.items()
        ],
    }
    if code is not None:
        out["code"] = code
    return out


def _unauthenticated_failure(backend: Backend) -> dict:
    return {
        **backend.ref(),
        "error": END_USER_TOKEN_REQUIRED_MESSAGE,
        "code": END_USER_TOKEN_REQUIRED_CODE,
    }


def authorization(principal: Principal | None) -> Authorization | None:
    if principal is None or not principal.end_user:
        return None
    policy = state().authz
    return policy if policy.active(principal) else None


def missing_user(principal: Principal | None) -> Authorization | None:
    policy = state().authz
    return policy if policy.missing_user(principal) else None


def protected(principal: Principal | None, backend: Backend) -> bool:
    return backend.config.authz and authorization(principal) is not None


async def require_end_user(
    principal: Principal | None, backend: Backend, action: str, *, resource_id: str | None = None
) -> None:
    if not backend.config.authz:
        return
    policy = missing_user(principal)
    if policy is None or principal is None:
        return
    await policy.record_unauthenticated(principal, action, resource_id=resource_id)
    if policy.enforcing:
        raise EndUserTokenRequired()


async def require_kb(registry: Registry, principal: Principal | None, kb_id: str | None, action: str,
                     *, owner: Backend | None = None) -> None:
    backend = owner or registry.route(kb_id or "")
    target_id = kb_id if isinstance(kb_id, str) and kb_id and registry.route(kb_id) is backend else None
    await require_end_user(principal, backend, action, resource_id=target_id)
    if not protected(principal, backend):
        return
    policy = state().authz
    ids = {target_id} if target_id else set()
    allowed = await policy.decisions(principal, action, ids)
    not_allowlisted = bool(principal.kb_allowlist and kb_id not in principal.kb_allowlist)
    denied = not ids or allowed != ids or not_allowlisted
    if allowed is not None and denied:
        policy.removed(principal.end_user, action, ids, "write" if action in WRITE_ACTIONS else "read", dropped=1)
        if policy.enforcing:
            raise AuthzNotFound()


async def require_document(registry: Registry, principal: Principal | None, doc_id: str, action: str = VIEW,
                           *, document: dict | None = None) -> None:
    backend = registry.route(doc_id)
    kb_id = document.get("kb_id") if isinstance(document, dict) else None
    target_id = kb_id if isinstance(kb_id, str) and kb_id and registry.route(kb_id) is backend else None
    await require_end_user(principal, backend, action, resource_id=target_id)
    if protected(principal, backend):
        if document is None and action in WRITE_ACTIONS:
            document = await write_target(backend, f"/v1/documents/{doc_id}")
        elif document is None:
            document = await get_document(registry, doc_id)
        if document is None and action not in WRITE_ACTIONS:
            if state().authz.enforcing:
                raise AuthzNotFound()
            return
        await require_kb(registry, principal, document.get("kb_id") if isinstance(document, dict) else None,
                         action, owner=backend)


async def write_target(backend: Backend, path: str) -> dict:
    try:
        require(backend)
        target = await backend.json("GET", path)
    except UpstreamError as exc:
        if state().authz.enforcing and exc.status not in {403, 404, 405, 501}:
            raise
        target = None
    except ValueError:
        target = None
    return target if isinstance(target, dict) else {}


async def list_kbs(registry: Registry, principal: Principal | None = None) -> tuple[list[dict], list[dict]]:
    """All knowledge bases of all healthy backends, plus the backends that could not be listed."""

    async def one(backend: Backend) -> list[dict]:
        return [annotate_kb(kb, backend) for kb in await backend.knowledge_bases()]

    items: list[dict] = []
    unavailable: list[dict] = []
    backends = registry.backends
    unauth = missing_user(principal) if principal is not None else None
    if unauth is not None and principal is not None and any(b.config.authz for b in backends):
        await unauth.record_unauthenticated(principal, META)
    skip_authz = unauth is not None and unauth.enforcing
    active_backends = [b for b in backends if b.healthy and not (skip_authz and b.config.authz)]
    results = await asyncio.gather(*(one(b) for b in active_backends), return_exceptions=True)
    for backend, result in zip(active_backends, results):
        if isinstance(result, Exception):
            unavailable.append(_unlisted(backend, getattr(result, "message", str(result))))
        else:
            items.extend(result)
    for b in backends:
        if skip_authz and b.config.authz:
            if b.visible:
                unavailable.append(
                    _unlisted(
                        b,
                        END_USER_TOKEN_REQUIRED_MESSAGE,
                        code=END_USER_TOKEN_REQUIRED_CODE,
                        hide_kbs=True,
                    )
                )
        elif not b.healthy and b.visible:
            unavailable.append(_unlisted(b, b.last_error))
    policy = authorization(principal)
    if policy is not None:
        ids = {kb["id"] for kb in items if registry.by_id[kb["backend"]["id"]].config.authz}
        for entry in unavailable:
            if registry.by_id[entry["id"]].config.authz:
                ids.update(kb["id"] for kb in entry["knowledge_bases"])
        if principal.kb_allowlist:
            ids.intersection_update(principal.kb_allowlist)
        allowed = await policy.decisions(principal, META, ids)
        if allowed is not None:
            policy.removed(principal.end_user, META, ids - allowed, "list")
            if policy.enforcing:
                kept = []
                for kb in items:
                    if not registry.by_id[kb["backend"]["id"]].config.authz or kb["id"] in allowed:
                        kept.append(kb)
                items = kept
                for entry in unavailable:
                    if registry.by_id[entry["id"]].config.authz:
                        entry["knowledge_bases"] = [kb for kb in entry["knowledge_bases"] if kb["id"] in allowed]
    return items, unavailable


def _scope_groups(registry: Registry, kb_ids: list[str]) -> list[tuple[Backend, list[str]]]:
    """``[]`` means every knowledge base: each backend searches all of its own.

    Unavailable backends stay in, so the caller reports them instead of silently searching less.
    """

    if kb_ids:
        return [(registry.by_id[bid], ids) for bid, ids in registry.group(kb_ids).items()]
    return [(b, []) for b in registry.backends if b.visible]


def omitted_unauthenticated_backends(
    registry: Registry, kb_ids: list[str], principal: Principal | None
) -> list[dict]:
    """Protected backends omitted from an unscoped retrieval call because no end-user token was provided."""

    if kb_ids:
        return []
    unauth = missing_user(principal)
    if unauth is None or not unauth.enforcing:
        return []
    return [_unauthenticated_failure(b) for b, _ in _scope_groups(registry, kb_ids) if b.config.authz]


async def retrieval_groups(
    registry: Registry, kb_ids: list[str], principal: Principal | None,
) -> list[tuple[Backend, list[str]]]:
    groups = _scope_groups(registry, kb_ids)
    authz_groups = [(backend, ids) for backend, ids in groups if backend.config.authz]
    if not authz_groups:
        return groups
    unauth = missing_user(principal)
    if unauth is not None and principal is not None:
        explicit_authz_ids = [kb_id for _, ids in authz_groups for kb_id in ids]
        resource_id = explicit_authz_ids[0] if len(explicit_authz_ids) == 1 else None
        await unauth.record_unauthenticated(principal, RETRIEVE, resource_id=resource_id)
        if unauth.enforcing:
            if kb_ids:
                raise EndUserTokenRequired()
            return [(backend, ids) for backend, ids in groups if not backend.config.authz]
        return groups
    policy = authorization(principal)
    if policy is None:
        return groups
    allowed = await policy.list_ids(principal, RETRIEVE)
    if allowed is None:
        return groups
    allowed_groups = registry.group(sorted(allowed))
    narrowed = []
    for backend, ids in groups:
        if not backend.config.authz:
            narrowed.append((backend, ids))
            continue
        permitted = [
            kb_id
            for kb_id in (ids or allowed_groups.get(backend.id, []))
            if kb_id in allowed and (not principal.kb_allowlist or kb_id in principal.kb_allowlist)
        ]
        candidates = ids or list(backend.kb_names)
        policy.removed(principal.end_user, RETRIEVE, set(candidates) - set(permitted), "scope")
        if permitted:
            narrowed.append((backend, permitted))
    return narrowed if policy.enforcing else groups


async def _source_kbs(registry: Registry, sources: Iterable) -> set[str] | None:
    result = set()
    for source in sources:
        if not isinstance(source, str) or not source:
            return None
        try:
            doc = await get_document(registry, source)
        except UpstreamError:
            return None
        kb_id = doc.get("kb_id") if isinstance(doc, dict) else None
        if not isinstance(kb_id, str) or not kb_id or registry.route(kb_id) is not registry.route(source):
            return None
        result.add(kb_id)
    return result


async def require_wiki_sources(
    registry: Registry, principal: Principal, backend: Backend, kb_id: str, page: dict, action: str = VIEW
) -> None:
    await require_end_user(principal, backend, action, resource_id=kb_id)
    if not protected(principal, backend):
        return
    policy = state().authz
    sources = page.get("source_doc_ids")
    source_kbs = await _source_kbs(registry, sources) if isinstance(sources, list) and sources else None
    ids = registry.authz_ids(source_kbs or ())
    allowed = await policy.decisions(principal, action, ids)
    outside_allowlist = bool(principal.kb_allowlist and source_kbs and source_kbs.difference(principal.kb_allowlist))
    denied = source_kbs is None or ids != allowed or outside_allowlist
    if allowed is not None and denied:
        policy.removed(principal.end_user, action, (ids - allowed) or {kb_id}, "wiki_sources", dropped=1)
        if policy.enforcing:
            raise AuthzNotFound()


async def filter_hits(
    registry: Registry,
    principal: Principal | None,
    groups: list[tuple[Backend, list[str]]],
    hits: list[tuple[Backend, dict]],
) -> list[tuple[Backend, dict]]:
    policy = authorization(principal)
    if policy is None or not any(backend.config.authz for backend, _ in hits):
        return hits
    scopes = {backend.id: set(ids) for backend, ids in groups}

    async def resources(backend: Backend, hit: dict) -> tuple[set[str], bool]:
        kb_id = hit.get("kb_id")
        if not isinstance(kb_id, str) or not kb_id or registry.route(kb_id) is not backend:
            return set(), False
        ids = {kb_id}
        if hit.get("chunk_type") == "wiki_page":
            sources = hit.get("wiki_sources")
            if sources == [] and hit.get("wiki_slug") and backend.has("wiki.read"):
                try:
                    page = await backend.json(
                        "GET",
                        f"/v1/kbs/{kb_id}/wiki/page",
                        params={"slug": hit["wiki_slug"]},
                        timeout=get_settings().search_timeout_s,
                    )
                except UpstreamError:
                    return ids, False
                sources = page.get("source_doc_ids") if isinstance(page, dict) else None
            if not isinstance(sources, list) or not sources:
                return ids, False
            source_kbs = await _source_kbs(registry, sources)
            if source_kbs is None:
                return ids, False
            ids.update(source_kbs)
        scope = scopes.get(backend.id, set())
        in_scope = (not scope or kb_id in scope) and (
            not principal.kb_allowlist or ids.issubset(principal.kb_allowlist)
        )
        return ids, in_scope

    candidates = [(backend, hit) for backend, hit in hits if backend.config.authz]
    resolutions = await asyncio.gather(*(resources(backend, hit) for backend, hit in candidates))
    ids = registry.authz_ids(kb_id for required, _ in resolutions for kb_id in required)
    allowed = await policy.decisions(principal, RETRIEVE, ids)
    if allowed is None:
        return hits
    reviewed = iter(resolutions)
    kept, removed = [], set()
    for backend, hit in hits:
        if not backend.config.authz:
            kept.append((backend, hit))
            continue
        required, in_scope = next(reviewed)
        denied = registry.authz_ids(required) - allowed
        if in_scope and not denied:
            kept.append((backend, hit))
        else:
            removed.update(denied or required)
    policy.removed(principal.end_user, RETRIEVE, removed, "results", dropped=len(hits) - len(kept))
    return kept if policy.enforcing else hits


def rrf_merge(lists: list[list[dict]], top_k: int) -> list[dict]:
    """Reciprocal rank fusion: backend scores are not comparable, ranks are."""

    if len(lists) == 1:
        return lists[0][:top_k]
    fused: list[tuple[float, int, dict]] = []
    for items in lists:
        for rank, item in enumerate(items):
            fused.append((1.0 / (RRF_K + rank + 1), rank, item))
    fused.sort(key=lambda x: (-x[0], x[1]))
    out = []
    for score, _, item in fused[:top_k]:
        out.append({**item, "fused_score": round(score, 6)})
    return out


class SearchOutcome(NamedTuple):
    hits: list[dict]
    failed: list[dict]  # per backend: ref, error, code
    traces: list[dict]  # per backend, when asked for
    warnings: list[str]  # what a backend says about its results, e.g. a degraded vector leg


async def search(
    registry: Registry,
    kb_ids: list[str],
    body: dict,
    top_k: int,
    *,
    fan_out: bool = False,
    principal: Principal | None = None,
    selected: list[tuple[Backend, list[str]]] | None = None,
    original: bool = False,
) -> SearchOutcome:
    """Search across backends.

    ``fan_out``: this call is one of several the caller runs in parallel, so it gets the short timeout too.
    """

    groups = await retrieval_groups(registry, kb_ids, principal) if selected is None else selected
    omitted = omitted_unauthenticated_backends(registry, kb_ids, principal) if selected is None else []
    if not groups:
        if authorization(principal) and _scope_groups(registry, kb_ids):
            return SearchOutcome([], [], [], [])
        if omitted:
            return SearchOutcome([], omitted, [], [])
        raise UpstreamError(503, "backend_unavailable", "没有可用的知识后端")
    if len(groups) == 1:
        require(groups[0][0])
    trace: list[dict] = []
    warnings: list[str] = []

    async def one(backend: Backend, ids: list[str]) -> list[dict]:
        # an unhealthy backend fails its own group only; the others still answer
        require(backend)
        data = await backend.json(
            "POST",
            "/v1/search",
            json={**body, "kb_ids": ids, "top_k": top_k},
            timeout=get_settings().search_timeout_s if fan_out or len(groups) > 1 else None,
        )
        hide_diagnostics = protected(principal, backend) and state().authz.enforcing
        if not hide_diagnostics and isinstance((data or {}).get("trace"), dict):
            trace.append({"backend": backend.id, **data["trace"]})
        for warning in [] if hide_diagnostics else (data or {}).get("warnings") or []:
            warnings.append(f"{backend.config.label}：{warning}" if len(groups) > 1 else str(warning))
        return [{**hit, "backend": backend.id} for hit in (data or {}).get("items", [])]

    if len(groups) == 1:
        results = [await one(*groups[0])]
    else:
        results = await asyncio.gather(*(one(b, ids) for b, ids in groups), return_exceptions=True)
    lists, failed = [], []
    for (backend, _), result in zip(groups, results):
        if isinstance(result, Exception):
            failed.append(failure(backend, result))
            logger.warning("search on %s failed: %s", backend.id, result)
        else:
            lists.append(result)
    if not lists:
        codes = {f["code"] for f in failed}
        raise UpstreamError(
            502,
            codes.pop() if len(codes) == 1 else "backend_error",
            "所有知识后端检索都失败了：" + "；".join(f"{f['label']}：{f['error']}" for f in failed),
        )
    hits = rrf_merge(lists, top_k) if len(groups) > 1 else lists[0]
    if selected is None:
        tagged_hits = [(registry.by_id[hit["backend"]], hit) for hit in hits]
        filtered_hits = await filter_hits(registry, principal, groups, tagged_hits)
        hits = [hit for _, hit in filtered_hits]
    if not original and principal and principal.user:
        hits = await apply_to_hits(
            state().revisions, principal, _revision_kb_ids(groups), hits,
            str(body.get("query") or ""), top_k, _revision_source,
        )
    return SearchOutcome(hits, [*failed, *omitted], trace, warnings)


def _revision_kb_ids(groups: list[tuple[Backend, list[str]]]) -> list[str]:
    kb_ids = []
    for backend, selected_ids in groups:
        if backend.healthy and not backend.config.authz:
            kb_ids.extend(selected_ids)
    return kb_ids


async def _revision_source(rec):
    current = state().registry
    try:
        doc = await get_document(current, rec['doc'])
        if doc and doc.get('kb_id') == rec['kb']:
            return {**doc, 'backend': current.route(rec['kb']).id}
    except UpstreamError:
        return None
    return None


def revision_note(principal, kb, docs, query=''):
    if not principal or not principal.user:
        return ''
    if not docs or not kb:
        return ''
    if state().registry.route(kb).config.authz:
        return ''
    store = state().revisions
    rows = store.active(principal, kb, store.day(principal.user, query))
    return describe([r for r in rows if r['doc'] in docs])


async def get_document(registry: Registry, doc_id: str) -> dict | None:
    """``None`` when the backend has no such document; an unavailable backend raises (it is not "not found")."""

    backend = registry.route(doc_id)
    require(backend)
    try:
        return await backend.json("GET", f"/v1/documents/{doc_id}")
    except UpstreamError as exc:
        if exc.status == 404:
            return None
        raise


async def read_content(registry: Registry, doc_id: str, level: str) -> str:
    backend = registry.route(doc_id)
    require(backend, "content.L2" if level == "L2" else None)
    return await backend.text("GET", f"/v1/documents/{doc_id}/content", params={"level": level})


async def read_chunks(registry: Registry, doc_id: str, offset: int, limit: int) -> dict:
    backend = registry.route(doc_id)
    require(backend)
    return await backend.json("GET", f"/v1/documents/{doc_id}/chunks", params={"offset": offset, "limit": limit})


async def list_documents(registry: Registry, kb_id: str, *, limit: int = 2000, status: str | None = None) -> list[dict]:
    backend = registry.route(kb_id)
    require(backend)
    out: list[dict] = []
    while len(out) < limit:
        params: dict[str, Any] = {"limit": min(500, limit - len(out)), "offset": len(out)}
        if status:
            params["status"] = status
        page = await backend.json("GET", f"/v1/kbs/{kb_id}/documents", params=params)
        items = (page or {}).get("items", [])
        out.extend(items)
        if not items or len(out) >= int((page or {}).get("total") or 0):
            break
    return out


async def grep(
    registry: Registry,
    kb_ids: list[str],
    pattern: str,
    *,
    max_results: int = 50,
    max_lines_per_doc: int = 10,
    principal: Principal | None = None,
    selected: list[tuple[Backend, list[str]]] | None = None,
) -> dict:
    """Merged ``POST /v1/grep`` of the backends in scope.

    Backends without ``grep`` are listed in ``skipped_backends``; unavailable ones, and those whose grep
    failed, in ``failed_backends``.
    """

    groups = await retrieval_groups(registry, kb_ids, principal) if selected is None else selected
    omitted = omitted_unauthenticated_backends(registry, kb_ids, principal) if selected is None else []
    eligible = [(b, ids) for b, ids in groups if b.healthy and b.has("grep")]
    skipped = [b.ref() for b, _ in groups if b.healthy and not b.has("grep")]
    down = [
        {**b.ref(), "error": f"{b.config.label} 当前不可用：{b.last_error}", "code": "backend_unavailable"}
        for b, _ in groups
        if not b.healthy
    ]
    body = {"pattern": pattern, "max_results": max_results, "max_lines_per_doc": max_lines_per_doc}
    timeout = get_settings().search_timeout_s if len(eligible) > 1 else None
    outcomes = await asyncio.gather(
        *(b.json("POST", "/v1/grep", json={**body, "kb_ids": ids}, timeout=timeout) for b, ids in eligible),
        return_exceptions=True,
    )
    found, failed = [], [*down, *omitted]
    for (backend, _), outcome in zip(eligible, outcomes):
        if isinstance(outcome, Exception):
            failed.append(failure(backend, outcome))
        else:
            found.append((backend, outcome))
    if eligible and not found:
        first = outcomes[0]
        raise first if isinstance(first, UpstreamError) else UpstreamError(502, "backend_unavailable", str(first))
    matches = [(backend, match) for backend, result in found for match in result.get("matches") or []]
    reviewed = await filter_hits(registry, principal, groups, matches[:max_results])
    policy = authorization(principal)
    if policy is not None and policy.enforcing:
        found = [
            (
                backend,
                result
                if not backend.config.authz
                else {
                    "search_mode": result.get("search_mode"),
                    "total_documents": sum(owner is backend for owner, _ in reviewed),
                    "total_matches": sum(
                        len(match.get("lines") or []) for owner, match in reviewed if owner is backend
                    ),
                },
            )
            for backend, result in found
        ]
    out = {
        "pattern": pattern,
        "search_mode": found[0][1].get("search_mode") if found else "regex",
        "total_matches": sum(int(result.get("total_matches") or 0) for _, result in found),
        "total_documents": sum(int(result.get("total_documents") or 0) for _, result in found),
        "has_more": any(result.get("has_more") for _, result in found)
        or sum(1 for backend, _ in matches if policy is None or not policy.enforcing or not backend.config.authz)
        > max_results,
        "matches": [match for _, match in reviewed],
    }
    for hit in out['matches']:
        revisions = revision_note(principal, hit.get('kb_id'), [hit.get('doc_id')], pattern)
        if revisions:
            hit['revisions'] = revisions
    if skipped:
        out["skipped_backends"] = skipped
    if failed:
        out["failed_backends"] = failed
    return out


def grep_view(result: dict) -> dict:
    """The contract grep result in the camelCase shape DA's doc_grep and the MCP tool have always returned."""

    out = {
        "pattern": result["pattern"],
        "searchMode": result["search_mode"],
        "totalMatches": result["total_matches"],
        "totalDocuments": result["total_documents"],
        "hasMore": result["has_more"],
        "matches": [
            {
                **({"revisions": m["revisions"]} if m.get("revisions") else {}),
                "docId": m["doc_id"],
                "kbId": m["kb_id"],
                "title": m.get("title"),
                "fileName": m.get("file_name"),
                "pageId": f"{m['doc_id']}:L1",
                "pageType": "structure_md",
                "lines": [{"lineNumber": x["line_number"], "text": x["text"]} for x in m.get("lines") or []],
            }
            for m in result["matches"]
        ],
    }
    for key in ("skipped_backends", "failed_backends"):
        if key in result:
            out[key] = result[key]
    return out


async def structure(
    registry: Registry, doc_id: str, *, offset: int = 0, limit: int = 30000, heading: str | None = None
) -> dict | None:
    """``GET /v1/documents/{id}/structure``; ``None`` when ``heading`` is not in the document."""

    backend = registry.route(doc_id)
    require(backend, "content.structure")
    params: dict[str, Any] = {"offset": offset, "limit": limit}
    if heading:
        params["heading"] = heading
    try:
        return await backend.json("GET", f"/v1/documents/{doc_id}/structure", params=params)
    except UpstreamError as exc:
        if exc.status == 404 and heading:
            return None
        raise
