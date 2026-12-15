"""Human-confirmed knowledge revisions on a verified enterprise conversation."""
from __future__ import annotations

from datetime import date
from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import ops
from ..access import MANAGE, READ
from ..auth import CAP_MANAGE, AuthError
from ..authz import VIEW
from ..deps import authorize, governed, registry, state
from ..registry import require
from ..revisions import today
from .knowledge_context import KB_ID, MAX_BODY, _owner

router = APIRouter(prefix="/v1/sessions")


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["list", "date", "find", "read", "submit", "approve", "reject", "revert"]
    kb: str = Field(min_length=1, max_length=200)
    doc: str = Field(default="", max_length=200)
    query: str = Field(default="", max_length=300)
    seq: int = Field(default=0, ge=0, le=10_000_000)
    offset: int = Field(default=0, ge=0, le=10_000_000)
    digest: str = Field(default="", max_length=64)
    kind: Literal["append", "retire", "update", "correct"] = "update"
    scope: Literal["session", "library"] = "session"
    replacement: str = Field(default="", max_length=8000)
    basis: str = Field(default="", max_length=500)
    effective: date | None = None
    base: int = Field(default=0, ge=0, le=2**63 - 1)
    id: int = Field(default=0, ge=0, le=2**63 - 1)


async def parse_request(request):
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > MAX_BODY:
            raise AuthError(413, "修订内容过长")
    try:
        return RevisionRequest.model_validate_json(raw)
    except ValidationError as exc:
        raise AuthError(400, "请检查修订内容、日期和来源信息") from exc


def source_info(chunk):
    text = str(chunk.get('content') or '')
    return dict(seq=chunk.get('seq'), original=text, section=chunk.get('context_header') or '',
                digest=sha256(text.encode()).hexdigest())


async def document(kb, doc_id):
    if not KB_ID.fullmatch(doc_id) or registry().route(kb) is not registry().route(doc_id):
        raise AuthError(400, "无效的原文编号")
    doc = await ops.get_document(registry(), doc_id)
    if not doc or doc.get('kb_id') != kb:
        raise AuthError(404, "原文不属于这个知识库或已删除")
    return doc


async def original(kb, doc_id, seq, digest):
    doc = await document(kb, doc_id)
    page = await ops.read_chunks(registry(), doc_id, max(0, seq - 1), 3)
    chunk = next((c for c in page['items'] if c.get('seq') == seq), None)
    if not chunk or source_info(chunk)['digest'] != digest:
        raise AuthError(409, "原文已变化，请重新定位片段")
    text = str(chunk.get('content') or '')
    if not text.strip() or len(text) > 8000:
        raise AuthError(400, "请选择非空且不超过 8000 字的原文片段")
    return dict(doc=doc_id, title=doc.get('title') or doc.get('file_name') or doc_id,
                seq=seq, digest=digest, original=text)


async def find_sources(req, principal):
    backend = registry().route(req.kb)
    if req.doc:
        doc = await document(req.kb, req.doc)
        page = await ops.read_chunks(registry(), req.doc, req.offset, 12)
        return {"chunks": [source_info(c) for c in page['items']], "total": page.get('total'),
                "title": doc.get('title') or doc.get('file_name')}
    if req.query:
        result = await ops.search(registry(), [req.kb], {"query": req.query, "include_wiki": False},
                                  12, principal=principal, original=True)
        hits = [dict(doc=h['doc_id'], title=h.get('title') or h.get('file_name'),
                     seq=h.get('seq') or 0, preview=str(h.get('content') or '')[:180])
                for h in result.hits if h.get('doc_id') and h.get('kb_id') == req.kb]
        return {"items": hits}
    page = await backend.json('GET', f'/v1/kbs/{req.kb}/documents', params={'limit': 50, 'offset': req.offset})
    return {"items": [dict(doc=d['id'], title=d.get('title') or d.get('file_name'), seq=0)
                      for d in page['items']], "total": page.get('total')}


def visible(rec):
    return {**{k: v for k, v in rec.items() if k not in {'tenant', 'session', 'digest'}},
            'scope': 'session' if rec['session'] else 'library'}


async def submit(req, principal, owner):
    user = principal.user
    local = req.scope == 'session'
    if not local and not req.basis:
        raise AuthError(400, "请填写共享修订的依据")
    current = await original(req.kb, req.doc, req.seq, req.digest)
    if req.kind != 'retire' and not req.replacement:
        raise AuthError(400, "请填写与原文不同的修订内容")
    if not local and owner:
        principal.require(CAP_MANAGE)
        authorize(principal, req.kb, MANAGE)
    record = dict(current, tenant=user.tenant, author=user.user, kb=req.kb, session=user.session if local else '',
                  basis=req.basis or '本次对话说明', kind=req.kind, effective=str(req.effective or today()),
                  replacement='' if req.kind == 'retire' else req.replacement, base=req.base)
    return state().revisions.submit(record, local or owner)


async def review(req, principal, owner):
    user = principal.user
    if not req.id:
        raise AuthError(400, '缺少修订编号')
    rows = state().revisions.history(user.tenant, req.kb, user.user, user.session, owner, req.id)
    if not rows:
        raise AuthError(404, '修订不存在')
    rec = rows[0]
    if not rec['session']:
        principal.require(CAP_MANAGE)
        authorize(principal, req.kb, MANAGE)
    elif req.action != 'revert':
        raise AuthError(400, '对话修订无需审核')
    if req.action == 'approve':
        await original(req.kb, rec['doc'], rec['seq'], rec['digest'])
    return state().revisions.review(rec, user.user, req.action)


@router.post("/{session_id}/revisions")
async def revisions(session_id: str, request: Request):
    principal, tenant, actor = await _owner(request, session_id)
    if not principal.user or principal.name != 'plugin' or principal.user.actor != 'plugin:kb-manager':
        raise AuthError(403, '请在已登录的任务中确认修订')
    req = await parse_request(request)
    refs = state().knowledge_contexts.get(session_id, tenant, actor) or []
    if not any(ref['kb_id'] == req.kb and not ref.get('folder') for ref in refs):
        raise AuthError(403, '请在本任务中选中整个目标知识库后再修订')
    authorize(principal, req.kb, READ)
    await ops.require_kb(registry(), principal, req.kb, VIEW)
    backend = registry().route(req.kb)
    require(backend)
    if governed(req.kb) or backend.config.authz:
        raise AuthError(403, '此库由独立权限服务管理，暂不开放修订')
    owner = state().access.get(req.kb).allows(principal.user, MANAGE) and not backend.config.readonly
    store = state().revisions
    if req.action == 'date':
        store.set_day(principal.user, req.effective.isoformat() if req.effective else '')
        return {'day': store.day(principal.user)}
    if req.action == 'list':
        rows = store.history(tenant, req.kb, actor, session_id, owner)
        return dict(owner=owner, readonly=backend.config.readonly, today=today(), day=store.day(principal.user), items=[visible(r) for r in rows])
    if req.action == 'find':
        return await find_sources(req, principal)
    if req.action == 'read':
        source = await original(req.kb, req.doc, req.seq, req.digest)
        versions = store.versions(tenant, req.kb, req.doc, session_id, req.seq, req.digest,
                                  author=actor, day=store.day(principal.user))
        return dict(source, **versions)
    if req.action == 'submit':
        if backend.config.readonly and req.scope == 'library':
            raise AuthError(403, '只读知识库仅支持对话修订')
        result = await submit(req, principal, owner)
    else:
        if backend.config.readonly and req.action == 'approve':
            raise AuthError(403, '只读知识库不可发布')
        result = await review(req, principal, owner)
    state().audit.write(principal.user, principal.name, 'revision.' + req.action, req.kb,
                        result['status'], revision=result['id'])
    return result


def _excerpt(row):
    if row['kind'] == 'retire':
        return '此片段已废止，不能再用作现行依据。'
    text = row['replacement']
    if len(text) <= 1800:
        return text
    # Center a bounded excerpt on the edit, including changes deep inside a large passage.
    before = row['original']
    changed = next((i for i, (a, b) in enumerate(zip(before, text)) if a != b), len(text))
    offset = max(0, min(len(text) - 1800, changed - 600))
    return ('…' if offset else '') + text[offset:offset + 1800] + ('…' if offset + 1800 < len(text) else '')


async def turn_revisions(principal, refs, query):
    store = state().revisions
    day = store.day(principal.user, query)
    rows = []
    for ref in refs:
        kb = ref['kb_id']
        if ref.get('folder') or registry().route(kb).config.authz:
            continue
        await ops.require_kb(registry(), principal, kb, VIEW)
        rows.extend(store.active(principal, kb, day))
    if not rows:
        return None
    # Short follow-ups often have no searchable words. Keep recent changes as well as keyword hits.
    matched = {r['id'] for r in store.matching(query, rows)}
    rows.sort(key=lambda r: (r['id'] in matched, r['reviewed'], r['id']), reverse=True)
    items = []
    for row in rows[:5]:
        try:
            await original(row['kb'], row['doc'], row['seq'], row['digest'])
        except AuthError as exc:
            if exc.status not in (400, 404, 409):
                raise
            continue
        items.append(dict(kb_id=row['kb'], id=row['id'], title=row['title'][:250],
                          passage=row['seq'] + 1, effective=row['effective'], content=_excerpt(row)))
    return dict(day=day, items=items) if items else None
