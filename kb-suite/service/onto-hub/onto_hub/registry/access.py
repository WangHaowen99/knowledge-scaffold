"""Roles on a package (contract ontology-package/v1 §2, §8).

- ``asker`` may read and ask, ``builder`` may also build, ``owner`` may also manage.
- The package's owner, users and groups named in ``members``, everyone in the tenant when ``tenant_read``
  (as asker), and the tenant role ``onto-admin`` (owner of every package of its tenant).
- A call without a user (a bare service key under trust ``optional``/``required``) acts for the service
  itself: no role limit, only its key's capabilities. Trust ``required`` refuses such calls for the keys
  listed in ``ONTOHUB_TRUST_REQUIRED_KEYS``.
"""

from __future__ import annotations

from typing import Any

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from ..deps import MANAGE, READ, WRITE

ASKER, BUILDER, OWNER = "asker", "builder", "owner"
ROLES = (ASKER, BUILDER, OWNER)
RANK = {ASKER: 1, BUILDER: 2, OWNER: 3}
ROLE_FOR = {READ: ASKER, WRITE: BUILDER, MANAGE: OWNER}
ADMIN_ROLE = "onto-admin"
MEMBER_TYPES = ("user", "group")
MAX_MEMBERS = 200
ACTION_WORDS = {READ: "查看", WRITE: "构建或修改", MANAGE: "管理"}


def default_access(owner: str, owner_name: str = "") -> dict[str, Any]:
    return {"owner": owner, "owner_name": owner_name or owner, "members": [], "tenant_read": False}


def _higher(current: str | None, role: str) -> str:
    if current is None or RANK[role] > RANK[current]:
        return role
    return current


def role_of(caller: Caller, package: dict[str, Any]) -> str | None:
    if caller.user is None:
        return OWNER
    if package.get("tenant") != caller.tenant:
        return None
    if caller.has_role(ADMIN_ROLE):
        return OWNER
    access = package.get("access") or {}
    if access.get("owner") == caller.user:
        return OWNER
    principals = caller.principals()
    role: str | None = ASKER if access.get("tenant_read") else None
    for member in access.get("members") or []:
        if f"{member.get('type')}:{member.get('id')}" in principals and member.get("role") in RANK:
            role = _higher(role, member["role"])
    return role


def allows(role: str | None, capability: str) -> bool:
    return role is not None and RANK[role] >= RANK[ROLE_FOR[capability]]


def check(caller: Caller, package: dict[str, Any], capability: str) -> str:
    """The caller's role on ``package``; 404 when it may not even see it, 403 when the role is too low."""
    caller.require(capability)
    role = role_of(caller, package)
    if role is None:
        raise ApiError("not_found", "本体包不存在")
    if not allows(role, capability):
        raise ApiError("forbidden", f"没有{ACTION_WORDS[capability]}这个本体包的权限")
    return role


def _member(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ApiError("bad_request", "成员格式不对")
    kind, ident, role = raw.get("type"), str(raw.get("id") or "").strip(), raw.get("role")
    if kind not in MEMBER_TYPES or not ident or role not in RANK:
        raise ApiError("bad_request", "成员要有 type（user|group）、id 和 role（owner|builder|asker）")
    member = {"type": kind, "id": ident, "name": str(raw.get("name") or ident), "role": role}
    if isinstance(raw.get("size"), int) and kind == "group":
        member["size"] = raw["size"]
    return member


def validated(body: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    members = body.get("members", current.get("members") or [])
    if not isinstance(members, list) or len(members) > MAX_MEMBERS:
        raise ApiError("bad_request", f"members 要是列表，最多 {MAX_MEMBERS} 项")
    cleaned: list[dict[str, Any]] = []
    for raw in members:
        member = _member(raw)
        if (member["type"], member["id"]) == ("user", body.get("owner", current.get("owner"))):
            continue
        cleaned = [m for m in cleaned if (m["type"], m["id"]) != (member["type"], member["id"])] + [member]
    owner = str(body.get("owner") or current.get("owner") or "").strip()
    if not owner:
        raise ApiError("bad_request", "owner 不能为空")
    owner_name = str(body.get("owner_name") or (current.get("owner_name") if owner == current.get("owner") else "")
                     or owner)
    return {"owner": owner, "owner_name": owner_name, "members": cleaned,
            "tenant_read": bool(body.get("tenant_read", current.get("tenant_read", False)))}


def public(access: dict[str, Any]) -> dict[str, Any]:
    """§8 shape; the owner is listed first among the members."""
    owner = {"type": "user", "id": access.get("owner"), "name": access.get("owner_name") or access.get("owner"),
             "role": OWNER}
    members = [owner] + [m for m in access.get("members") or [] if (m["type"], m["id"]) != ("user", owner["id"])]
    return {"owner": access.get("owner"), "members": members, "tenant_read": bool(access.get("tenant_read"))}
