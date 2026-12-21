"""Enterprise capability, owner and management operations."""

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import knowledge_access as access
from ..deps import require
from ..enterprise import audit, require_member
from ..enterprise_documents import managed_library, mutable_ids
from ..enterprise_store import assigned_actions
from ..knowledge_data import publish
from ..knowledge_policy import change_policy
from ..knowledge_schemas import (
    AssignmentChange, Effective, Lookup, Mutable, MutableResult, OwnerChange, OwnerQuery,
    PolicyChange, Preview, Rename, RoleChange, ShareOptions, ShareRevocation,
)
from ..management import authority
from ..membership import MembershipUnavailable
from .access import Recorded

router = APIRouter(prefix="/enterprise/v1", tags=["enterprise"])
gateway = require("access")
manager = require("admin")


@router.post("/management/role")
async def role(request: Request, body: RoleChange, caller=Depends(manager)) -> Recorded:
    service = request.app.state.service
    async with service.operation(caller, body, "management.role", write=True, sync_edges=not body.enabled,
                                 all_tenants=body.scope == "platform") as conn:
        actor = await authority(conn, body)
        if actor.role == "space":
            raise HTTPException(403, "空间管理员不能编辑角色")
        old, role_id, version = await publish(conn, body, caller)
        verb = "停用" if not body.enabled else "更新" if old else "复制" if body.copied_from else "新建"
        await audit(conn, caller, body, "management.role", extra={
            "role": role_id, "before": old.model_dump() if old else None, "source": "admin",
            "after": dict(body.model_dump(exclude={"actor_id", "platform_admin"}), role_id=role_id, version=version),
            "summary": f"{verb} · {body.name} v{version} · 涉及 {old.usage_count if old else 0} 条授权",
        })
    return Recorded()


async def assign(service, caller, body, is_admin):
    async def check(conn, target):
        return await access.targets(conn, target, await authority(conn, target) if is_admin else None)

    async with service.operation(caller, body, "management.assignment" if is_admin else "owner.share",
                                 write=True, sync_edges=True, recipients=check, verify_member=not is_admin) as conn:
        await access.change(conn, caller, body, await authority(conn, body) if is_admin else None)
    return Recorded()


@router.post("/management/assignment")
async def assignment(request: Request, body: AssignmentChange, caller=Depends(manager)) -> Recorded:
    return await assign(request.app.state.service, caller, body, True)


@router.post("/management/revoke-share")
async def revoke_share(request: Request, body: ShareRevocation, caller=Depends(manager)) -> Recorded:
    service = request.app.state.service
    async with service.operation(caller, body, "management.revoke-share", write=True, sync_edges=True) as conn:
        await access.revoke_share(conn, caller, body, await authority(conn, body))
    return Recorded()


@router.post("/shares/change")
async def share(request: Request, body: OwnerChange, caller=Depends(gateway)) -> Recorded:
    return await assign(request.app.state.service, caller, body, False)


@router.post("/shares/query")
async def shares(request: Request, body: OwnerQuery, caller=Depends(gateway)) -> ShareOptions:
    service = request.app.state.service
    async with service.operation(caller, body, "owner.options", verify_member=True) as conn:
        options = await access.share_options(conn, body)
    if service.membership and options.users:
        try:
            active = await service.membership.active_ids(body.tenant_id, [m.user_id for m in options.users])
        except MembershipUnavailable:
            raise HTTPException(503, "暂时无法核验组织成员") from None
        options.users = [m for m in options.users if m.user_id in active]
    return options


@router.post("/management/policy-preview")
async def preview(request: Request, body: PolicyChange, caller=Depends(manager)) -> Preview:
    service = request.app.state.service
    async with service.operation(caller, body, "management.policy-preview") as conn:
        return await change_policy(conn, caller, body, await authority(conn, body),
                                   enabled_backends=service.enabled_backends, commit=False)


@router.post("/management/policy")
async def policy(request: Request, body: PolicyChange, caller=Depends(manager)) -> Recorded:
    service = request.app.state.service
    async with service.operation(caller, body, "management.policy", write=True, sync_edges=True) as conn:
        await change_policy(conn, caller, body, await authority(conn, body),
                            enabled_backends=service.enabled_backends, commit=True)
    return Recorded()


@router.post("/management/lookup")
async def lookup(request: Request, body: Lookup, caller=Depends(manager)) -> Effective:
    service = request.app.state.service
    async with service.operation(caller, body, "management.lookup") as conn:
        answer = await access.lookup(conn, body, await authority(conn, body), enabled_backends=service.enabled_backends)
    if service.membership:
        try:
            if not await service.membership.active(body.tenant_id, body.user_id):
                raise HTTPException(403, "成员已离开组织")
        except MembershipUnavailable:
            raise HTTPException(503, "暂时无法核验组织成员") from None
    return answer


@router.post("/documents/mutable")
async def mutable(request: Request, body: Mutable, caller=Depends(gateway)) -> MutableResult:
    async with request.app.state.service.operation(caller, body, "documents.mutable") as conn:
        await require_member(conn, body.tenant_id, body.user_id)
        kb = await managed_library(conn, body)
        ids = await mutable_ids(conn, body, kb["owner"] == body.user_id, body.doc_ids, body.action)
        await audit(conn, caller, body, "documents.mutable", space_id=kb["space_id"],
                    result="success" if set(body.doc_ids) <= set(ids) else "denied")
        return MutableResult(allowed=ids)


@router.post("/kbs/rename")
async def rename(request: Request, body: Rename, caller=Depends(gateway)) -> Recorded:
    service = request.app.state.service
    async with service.operation(caller, body, "kb.rename", write=True) as conn:
        await require_member(conn, body.tenant_id, body.user_id)
        kb = await managed_library(conn, body)
        if kb["owner"] != body.user_id and "config" not in await assigned_actions(conn, body):
            raise HTTPException(403, "需要知识库配置权限")
        await conn.execute("UPDATE enterprise_kbs SET name=$3 WHERE tenant_id=$1 AND kb_id=$2",
                           body.tenant_id, body.kb_id, body.name)
        await audit(conn, caller, body, "kb.rename", space_id=kb["space_id"], extra={"name": body.name})
    return Recorded()
