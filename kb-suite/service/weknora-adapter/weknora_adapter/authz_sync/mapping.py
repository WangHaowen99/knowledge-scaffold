from collections import defaultdict
from dataclasses import dataclass

from .identifiers import library_id, space_id, user_id
from .reader import Snapshot

SPACE_ROLES = {
    "viewer": ("visitor", "wk_visitor", "访客"),
    "contributor": ("editor", "wk_editor", "编辑"),
    "admin": ("admin", "wk_admin", "管理员"),
    "owner": ("owner", "owner", "所有者"),
}
ORG_TIERS = {"viewer": "只读", "editor": "编辑", "admin": "管理员"}


def space_group(tenant: int, tier: str) -> str:
    return f"ext:wk/t{tenant}/{tier}"


def org_group(org: str, tier: str, source: int | None = None) -> str:
    path = f"o{org}" if source is None else f"o{org}/s{source}"
    return f"ext:wk/{path}/{tier}"


@dataclass(frozen=True)
class Desired:
    resources: dict
    identity: dict
    grants: dict


def map_snapshot(snapshot: Snapshot) -> Desired:
    tenants = set(snapshot.tenants)
    tenant_names = {tenant: (snapshot.tenant_names.get(tenant) or "").strip() or str(tenant) for tenant in tenants}
    org_tiers = tuple(ORG_TIERS)
    users = {user.id: user.active for user in snapshot.users}
    libraries = {row.id: row for row in snapshot.libraries if row.tenant in tenants}
    by_tenant = defaultdict(set)
    for library in libraries.values():
        by_tenant[library.tenant].add(library.id)
    organizations = {org: {} for org in snapshot.organizations}
    for member in snapshot.org_members:
        if member.org in organizations and member.tenant in tenants and member.role in ORG_TIERS:
            organizations[member.org][member.tenant] = org_tiers.index(member.role)

    groups: dict[str, set[tuple[str, str]]] = {}
    names: dict[str, str] = {}
    grants: dict[str, dict] = {}

    def grant(external_key, kind, subject, role, target_kind, target):
        if external_key in grants:
            raise ValueError("duplicate authorization grant key")
        grants[external_key] = {
            "external_key": external_key,
            "subject": {"type": kind, "id": subject},
            "role": role,
            "resource": {"type": target_kind, "id": target},
        }

    def add_group(group, name, members=()):
        groups[group] = set(members)
        names[group] = name

    creators = set()
    for tenant in tenants:
        name = tenant_names[tenant]
        for tier, role, label in SPACE_ROLES.values():
            group = space_group(tenant, tier)
            add_group(group, f"{name} 的{label}组")
            grant(f"tenant:{tenant}:{tier}:{role}", "group", group, role, "space", space_id(tenant))
        add_group(
            space_group(tenant, "all"),
            f"{name} 的全部成员组",
            (("group", space_group(tenant, tier)) for tier, _, _ in SPACE_ROLES.values()),
        )
        add_group(
            space_group(tenant, "contrib"),
            f"{name} 的编辑及以上组",
            (("group", space_group(tenant, tier)) for tier, _, _ in SPACE_ROLES.values() if tier != "visitor"),
        )
    for membership in snapshot.memberships:
        if membership.tenant not in tenants or not users.get(membership.user) or membership.role not in SPACE_ROLES:
            continue
        tier, _, _ = SPACE_ROLES[membership.role]
        groups[space_group(membership.tenant, tier)].add(("user", user_id(membership.user)))
        if tier != "visitor":
            creators.add((membership.tenant, membership.user))
    for library in libraries.values():
        if (library.tenant, library.creator) in creators:
            grant(f"creator:{library.id}", "user", user_id(library.creator), "wk_creator", "kb", library_id(library.id))

    for org, members in organizations.items():
        name = (snapshot.organization_names.get(org) or "").strip() or org
        add_group(
            org_group(org, "viewer"),
            f"{name} · 全部成员组",
            (("group", space_group(tenant, "all")) for tenant in members),
        )
        for source in members:
            for minimum, tier in enumerate(org_tiers):
                add_group(
                    org_group(org, tier, source),
                    f"{name} · {ORG_TIERS[tier]}及以上组（来源 {tenant_names[source]}）",
                    (
                        ("group", space_group(tenant, "contrib" if minimum else "all"))
                        for tenant, rank in members.items()
                        if tenant != source and rank >= minimum
                    ),
                )

    for share in snapshot.shares:
        members = organizations.get(share.org, {})
        library = libraries.get(share.item)
        if (
            share.source not in members
            or library is None
            or library.tenant != share.source
            or share.permission not in ORG_TIERS
        ):
            continue
        rank = org_tiers.index(share.permission)
        for tier in org_tiers[: rank + 1]:
            grant(
                f"share:{share.id}:{tier}",
                "group",
                org_group(share.org, tier, share.source),
                f"wk_share_{tier}",
                "kb",
                library_id(library.id),
            )
    catalog = {(agent.tenant, agent.id): agent for agent in snapshot.agents}
    for share in snapshot.agent_shares:
        members = organizations.get(share.org, {})
        agent = catalog.get((share.source, share.item))
        if share.source not in members or agent is None:
            continue
        audience = org_group(share.org, "viewer")
        if agent.mode == "all":
            targets = [("space", space_id(agent.tenant))]
        elif agent.mode == "selected":
            targets = [("kb", library_id(library)) for library in by_tenant[agent.tenant].intersection(agent.libraries)]
        else:
            continue
        for kind, target in targets:
            grant(f"agent-share:{share.id}:{target}", "group", audience, "wk_share_viewer", kind, target)

    external_users = []
    for user in sorted(snapshot.users, key=lambda user: user.id):
        identity = {"id": user_id(user.id), "active": user.active}
        if user.email:
            identity["emails"] = [{"value": user.email, "primary": True}]
        external_users.append(identity)

    return Desired(
        resources={
            "resources": [{"type": "space", "id": space_id(tenant)} for tenant in sorted(tenants)]
            + [
                {"type": "kb", "id": library_id(row.id), "parent": space_id(row.tenant)}
                for row in sorted(libraries.values())
            ]
        },
        identity={
            "users": external_users,
            "agents": [],
            "groups": [
                {
                    "id": group,
                    "displayName": names[group],
                    "members": [{"type": kind, "value": value} for kind, value in sorted(members)],
                }
                for group, members in sorted(groups.items())
            ],
        },
        grants={"grants": [grants[key] for key in sorted(grants)]},
    )
