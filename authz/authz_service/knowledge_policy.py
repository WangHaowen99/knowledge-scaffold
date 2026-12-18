"""Validate limits and preview the exact reductions applied to an owner's shares."""

import hashlib
import json

from fastapi import HTTPException

from .enterprise import audit
from .enterprise_schemas import MANAGED_BACKENDS
from .knowledge_data import assignments, audit_reduction, policies, roles, save_assignment
from .knowledge_schemas import Impact, Policy, Preview, ordered


def intersect(parent, child):
    if parent is None:
        return child
    if child is None:
        return parent
    return [v for v in child if v in parent]


def effective(rules, space):
    top = rules[None]
    sub = rules.get(space)
    if sub is None:
        return top.model_copy(update={"space_id": space})
    return Policy(space_id=space, enabled=top.enabled and sub.enabled,
                  subjects=intersect(top.subjects, sub.subjects),
                  actions=ordered(intersect(top.actions, sub.actions)),
                  role_ids=intersect(top.role_ids, sub.role_ids))


def retained(policy, item):
    if not policy.enabled or item.subject_type not in policy.subjects:
        return []
    if policy.role_ids is not None and item.role_id not in policy.role_ids:
        return []
    return ordered(set(policy.actions).intersection(item.actions))


def validate(top, rule, available):
    if rule.role_ids is not None and not set(rule.role_ids).issubset(available):
        raise HTTPException(403, "共享角色超出当前组织范围")
    if not rule.space_id or not rule.enabled:
        return
    if not top.enabled or not set(rule.subjects) <= set(top.subjects) or not set(rule.actions) <= set(top.actions):
        raise HTTPException(409, "空间不能扩大组织允许的共享对象或操作")
    if top.role_ids is not None and (rule.role_ids is None or not set(rule.role_ids) <= set(top.role_ids)):
        raise HTTPException(409, "空间不能扩大组织允许的角色范围")


async def change_policy(conn, caller, body, actor, *, commit, enabled_backends=MANAGED_BACKENDS):
    tenant, space = body.tenant_id, body.space_id
    if space:
        actor.check_space(space)
    elif actor.role == "space":
        raise HTTPException(403, "空间管理员不能修改组织共享上限")
    scope = [space] if space else None
    if space and not await conn.fetchval(
        """SELECT 1 FROM enterprise_spaces WHERE tenant_id=$1 AND space_id=$2
           AND backend_id IN ('dap', 'weknora') AND backend_id=ANY($3)""", tenant, space, list(enabled_backends),
    ):
        raise HTTPException(403, "请选用当前组织的可管理知识空间")
    rules = await policies(conn, tenant, scope)
    before = {k or "": p.model_dump() for k, p in rules.items()}
    if body.inherit:
        rules.pop(space, None)
        rule = None
    else:
        rule = Policy(**body.model_dump(include=set(Policy.model_fields)))
        validate(rules[None], rule, await roles(conn, tenant, counts=False))
        rules[space] = rule
    libraries = await conn.fetch(
        """SELECT kb_id, space_id FROM enterprise_kbs WHERE tenant_id=$1 AND NOT removed
           AND (CAST($2 AS text) IS NULL OR space_id=$2)""", tenant, space,
    )
    limits = {r["kb_id"]: effective(rules, r["space_id"]) for r in libraries}
    shares = await assignments(conn, tenant, scope, owner_only=True)
    changes = []
    impacts = []
    for grant in shares:
        after = retained(limits[grant.kb_id], grant)
        lost = [a for a in grant.actions if a not in after]
        if lost:
            changes.append((grant, after))
            impacts.append(Impact(kb_id=grant.kb_id, subject_type=grant.subject_type, subject_id=grant.subject_id,
                                  role_name=grant.role_name, lost=lost))
    after_rule = rule.model_dump() if rule else None
    snapshot = [tenant, space, before, after_rule, [g.model_dump() for g in shares]]
    revision = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    if commit:
        if body.revision != revision:
            raise HTTPException(409, "策略或共享记录已变化，请重新预览后保存")
        if rule:
            await conn.execute(
                """INSERT INTO knowledge_policies(tenant_id,space_key,settings) VALUES($1,$2,$3)
                   ON CONFLICT(tenant_id,space_key) DO UPDATE SET settings=EXCLUDED.settings""",
                tenant, space or "", after_rule,
            )
        else:
            await conn.execute("DELETE FROM knowledge_policies WHERE tenant_id=$1 AND space_key=$2", tenant, space)
        for (grant, after), impact in zip(changes, impacts, strict=True):
            await save_assignment(conn, tenant, grant, after)
            await audit_reduction(conn, caller, body, limits[grant.kb_id].space_id, grant, impact.lost,
                                  "空间收紧共享" if space else "组织收紧共享")
        await audit(conn, caller, body, "management.policy", space_id=space, extra={
            "source": "admin", "before": before.get(space or ""), "after": after_rule,
            "impacts": [i.model_dump() for i in impacts],
            "summary": ("空间" if space else "组织") + ("继承共享上限" if not rule else
                        "允许共享" if rule.enabled else "关闭共享") + f"，收紧 {len(impacts)} 条所有者共享",
        })
    return Preview(impacts=impacts, revision=revision)
