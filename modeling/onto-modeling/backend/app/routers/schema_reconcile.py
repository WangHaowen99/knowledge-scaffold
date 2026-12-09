"""对照数据表（API 契约 3.4）：P-18 对照结果、P-19 用户决定（设计 schema-modes 附录「第二批共用契约」）。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from ..api import deps
from ..api.errors import ApiError
from ..services import schema_reconcile

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["schema-reconcile"])


def _unavailable() -> ApiError:
    return ApiError("service_unavailable", "对照引擎不可用", 503, {"dependency": "schema_reconcile"})


@router.get("/schema-reconcile")
def get_schema_reconcile(project_id: str, request: Request):
    root = deps.require_owner(project_id, request)
    return schema_reconcile.view(root)


@router.post("/schema-reconcile/refresh")
async def refresh_schema_reconcile(project_id: str, request: Request):
    deps.require_writable(project_id, request)
    try:
        return await asyncio.to_thread(schema_reconcile.refresh, deps.workspaces, project_id, deps.username(request))
    except schema_reconcile.Unavailable:
        raise _unavailable() from None


@router.post("/schema-reconcile/decisions")
async def post_schema_decisions(project_id: str, request: Request):
    """用户把表里多出的项定为技术字段、不需要，或撤销（null）；写决定、重写对照结果，在主线提交一次。"""
    deps.require_writable(project_id, request)
    body = await deps.json_body(request)
    try:
        items = schema_reconcile.check_items(body.get("items"))
    except ValueError as exc:
        raise ApiError("invalid_argument", str(exc), 400, {"fields": {"items": "invalid"}}) from None
    try:
        return await asyncio.to_thread(schema_reconcile.decide, deps.workspaces, project_id, items,
                                       deps.username(request))
    except schema_reconcile.Unavailable:
        raise _unavailable() from None
    except ValueError as exc:
        # 脚本按当前对照结果判的（id 不存在、这一项不能这样定）：原样回消息
        raise ApiError("invalid_argument", str(exc) or "决定不合法", 400) from None
