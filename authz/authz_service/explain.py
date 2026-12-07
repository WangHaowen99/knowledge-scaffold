from collections import defaultdict, deque
from datetime import datetime, timezone

from .api.access import Action, Evaluation
from .schemas import ResourceRef, Subject


def _display_name(principal: dict) -> str | None:
    return principal.get("display_name") or principal.get("username")


def _applicable_permissions(roles, grant_resource_type: str, target_resource_type: str, role_permissions: list[str]) -> list[str]:
    """Return permissions from role_permissions that apply to target_resource_type when granted on grant_resource_type."""
    result = []
    for name in role_permissions:
        if roles.relation(name, grant_resource_type, "grant") is None:
            continue
        if roles.relation(name, target_resource_type, "check") is None:
            continue
        result.append(name)
    return sorted(set(result))


def _unmet_requirements(roles, action: str | None, effective_permissions: set[str]) -> list[str]:
    if action is None:
        return []
    requires = roles.permissions.get(action, {}).get("requires") or []
    return [req for req in requires if req not in effective_permissions]


class Inspector:
    def __init__(self, store, pdp, roles):
        self.store = store
        self.pdp = pdp
        self.roles = roles

    async def explain(self, subject: Subject, resource: ResourceRef, action: str | None = None) -> dict:
        now = datetime.now(timezone.utc)
        allowed: bool | None = None
        if action is not None:
            eval_req = Evaluation(subject=subject, action=Action(name=action), resource=resource)
            (allowed,) = await self.pdp.evaluate([eval_req])

        async with self.store.read() as (connection, _):
            resource_exists, parent_space = await self._load_resource(connection, resource)
            if not resource_exists:
                return {
                    "subject": {"type": subject.type, "id": subject.id, "display_name": None},
                    "resource": {"type": resource.type, "id": resource.id},
                    "action": action,
                    "allowed": allowed,
                    "paths": [],
                    "notes": ["resource not found"],
                }

            # Load principal / group info
            subject_row, subject_display, subject_enabled = await self._load_subject(connection, subject)
            if subject_row is None:
                return {
                    "subject": {"type": subject.type, "id": subject.id, "display_name": None},
                    "resource": {"type": resource.type, "id": resource.id},
                    "action": action,
                    "allowed": allowed,
                    "paths": [],
                    "notes": ["subject not found"],
                }

            if subject.type in ("user", "agent") and not subject_enabled:
                return {
                    "subject": {"type": subject.type, "id": subject.id, "display_name": subject_display},
                    "resource": {"type": resource.type, "id": resource.id},
                    "action": action,
                    "allowed": allowed,
                    "paths": [],
                    "notes": ["subject is disabled"],
                }

            # Starting principals: subject itself, plus linked enabled external users if platform user
            # Each entry: (principal_type, principal_id, prefix_steps)
            starts: list[tuple[str, str, list[dict]]] = [
                (
                    subject.type,
                    subject.id,
                    [
                        {
                            "kind": "subject",
                            "type": subject.type,
                            "id": subject.id,
                            "display_name": subject_display,
                        }
                    ],
                )
            ]

            if subject.type == "user" and subject_row["source"] == "platform":
                linked_rows = await connection.fetch(
                    """SELECT DISTINCT p.id, p.display_name, p.username, links.method
                       FROM user_links links
                       JOIN principals p ON p.id = links.external_user
                       WHERE links.platform_user = $1 AND p.type = 'user' AND p.source <> 'platform' AND p.enabled
                       ORDER BY p.id, links.method""",
                    subject.id,
                )
                seen_ext: set[str] = set()
                for row in linked_rows:
                    if row["id"] in seen_ext:
                        continue
                    seen_ext.add(row["id"])
                    starts.append(
                        (
                            "user",
                            row["id"],
                            [
                                {
                                    "kind": "subject",
                                    "type": subject.type,
                                    "id": subject.id,
                                    "display_name": subject_display,
                                },
                                {
                                    "kind": "link",
                                    "type": "user",
                                    "id": row["id"],
                                    "display_name": _display_name(dict(row)),
                                    "method": row["method"],
                                },
                            ],
                        )
                    )

            # Load group graph & display names
            groups_by_id = {
                row["id"]: row["display_name"]
                for row in await connection.fetch("SELECT id, display_name FROM groups")
            }
            # member (type, id) -> list[parent group_id]
            member_to_groups: dict[tuple[str, str], list[str]] = defaultdict(list)
            for row in await connection.fetch("SELECT group_id, type, member_id FROM group_members"):
                member_to_groups[(row["type"], row["member_id"])].append(row["group_id"])
            for key in member_to_groups:
                member_to_groups[key].sort()

            # Load relevant grants on target resource (and parent space if kb)
            target_pairs = [(resource.type, resource.id)]
            if resource.type == "kb" and parent_space is not None:
                target_pairs.append(("space", parent_space))

            grant_rows = await connection.fetch(
                """SELECT g.id, g.subject_type, g.subject_id, g.role, r.name AS role_name,
                          r.permissions, g.resource_type, g.resource_id, g.source, g.expires_at
                   FROM grants g
                   JOIN roles r ON r.id = g.role
                   WHERE (g.resource_type = $1 AND g.resource_id = $2)
                      OR ($3::text IS NOT NULL AND g.resource_type = 'space' AND g.resource_id = $3)
                   ORDER BY g.id""",
                resource.type,
                resource.id,
                parent_space,
            )

            grants_by_subject: dict[tuple[str, str], list[dict]] = defaultdict(list)
            for row in grant_rows:
                grants_by_subject[(row["subject_type"], row["subject_id"])].append(dict(row))

            # Collect all candidate paths (including expired tracking)
            raw_paths: list[dict] = []
            expired_skipped = 0
            all_effective_permissions: set[str] = set()

            for start_type, start_id, prefix_steps in starts:
                # BFS/DFS from (start_type, start_id) through groups, keeping simple paths (no cycles)
                queue: deque[tuple[str, str, list[dict], frozenset[str]]] = deque()
                init_visited = frozenset({start_id}) if start_type == "group" else frozenset()
                queue.append((start_type, start_id, prefix_steps, init_visited))

                while queue:
                    curr_type, curr_id, steps, visited_groups = queue.popleft()

                    for grant in grants_by_subject.get((curr_type, curr_id), ()):
                        expires_at = grant["expires_at"]
                        if expires_at is not None and now > expires_at:
                            expired_skipped += 1
                            continue
                        perms = _applicable_permissions(
                            self.roles, grant["resource_type"], resource.type, list(grant["permissions"])
                        )
                        if not perms:
                            continue
                        all_effective_permissions.update(perms)
                        via = "direct" if grant["resource_type"] == resource.type else "space_inherited"
                        grant_step = {
                            "kind": "grant",
                            "grant_id": grant["id"],
                            "role": grant["role"],
                            "role_name": grant["role_name"],
                            "resource_type": grant["resource_type"],
                            "resource_id": grant["resource_id"],
                            "source": grant["source"],
                            "expires_at": expires_at,
                        }
                        target_step = {
                            "kind": "target",
                            "type": resource.type,
                            "id": resource.id,
                            "via": via,
                        }
                        raw_paths.append(
                            {
                                "_start": (start_type, start_id),
                                "steps": [*steps, grant_step, target_step],
                                "permissions": perms,
                                "grant_id": grant["id"],
                                "role": grant["role"],
                                "role_name": grant["role_name"],
                                "via": via,
                                "expires_at": expires_at,
                            }
                        )

                    for parent_gid in member_to_groups.get((curr_type, curr_id), ()):
                        if parent_gid in visited_groups:
                            continue
                        group_step = {
                            "kind": "group",
                            "type": "group",
                            "id": parent_gid,
                            "display_name": groups_by_id.get(parent_gid),
                        }
                        queue.append((
                            "group",
                            parent_gid,
                            [*steps, group_step],
                            visited_groups | {parent_gid},
                        ))

            notes: list[str] = []
            if expired_skipped:
                notes.append(f"{expired_skipped} expired grant(s) excluded")

            # Check action filter and permission dependencies (e.g., kb.export requires kb.view)
            # In OpenFGA, a platform user is evaluated as OR over {platform_user, linked_ext_1, ...}.
            # Each candidate principal must independently satisfy `requires` (e.g., `export_grant and view`
            # is evaluated per OpenFGA user, NOT unioned across two different linked external users).
            # Group raw_paths by start principal (the OpenFGA user evaluated).
            perms_by_start: dict[tuple[str, str], set[str]] = defaultdict(set)
            for p in raw_paths:
                perms_by_start[p["_start"]].update(p["permissions"])

            if action is not None:
                requires = self.roles.permissions.get(action, {}).get("requires") or []
                qualified_starts = {
                    start for start, perms in perms_by_start.items()
                    if action in perms and all(req in perms for req in requires)
                }
                paths = [
                    {k: v for k, v in p.items() if k != "_start"}
                    for p in raw_paths
                    if action in p["permissions"] and p["_start"] in qualified_starts
                ]
                if not paths and any(action in p["permissions"] for p in raw_paths):
                    unmet = _unmet_requirements(self.roles, action, all_effective_permissions)
                    if unmet:
                        notes.append(f"action {action} requires {', '.join(unmet)}, which is not granted")
                    else:
                        notes.append(
                            f"action {action} requires {', '.join(requires)} on the same OpenFGA principal"
                        )
            else:
                paths = [{k: v for k, v in p.items() if k != "_start"} for p in raw_paths]

            # Detect cross-grant dependency note (e.g. kb.export granted on one path, kb.view on another)
            if action is not None and paths:
                requires = self.roles.permissions.get(action, {}).get("requires") or []
                if requires and not all(all(req in p["permissions"] for req in requires) for p in paths):
                    notes.append(f"action {action} satisfies prerequisite(s) {', '.join(requires)} across combined grants")

            if action is not None and bool(paths) != bool(allowed):
                notes.append(
                    f"derived paths ({len(paths)}) disagree with OpenFGA decision (allowed={allowed})"
                )

            return {
                "subject": {"type": subject.type, "id": subject.id, "display_name": subject_display},
                "resource": {"type": resource.type, "id": resource.id},
                "action": action,
                "allowed": allowed,
                "paths": paths,
                "notes": notes,
            }

    async def access(self, resource: ResourceRef, action: str | None = None) -> dict:
        now = datetime.now(timezone.utc)
        async with self.store.read() as (connection, _):
            resource_exists, parent_space = await self._load_resource(connection, resource)
            if not resource_exists:
                return {
                    "resource": {"type": resource.type, "id": resource.id},
                    "action": action,
                    "principals": [],
                    "notes": ["resource not found"],
                }

            grant_rows = await connection.fetch(
                """SELECT g.id, g.subject_type, g.subject_id, g.role, r.name AS role_name,
                          r.permissions, g.resource_type, g.resource_id, g.source, g.expires_at
                   FROM grants g
                   JOIN roles r ON r.id = g.role
                   WHERE (g.resource_type = $1 AND g.resource_id = $2)
                      OR ($3::text IS NOT NULL AND g.resource_type = 'space' AND g.resource_id = $3)
                   ORDER BY g.id""",
                resource.type,
                resource.id,
                parent_space,
            )

            # Load enabled principals (users & agents)
            principals_by_key: dict[tuple[str, str], dict] = {}
            for row in await connection.fetch(
                "SELECT type, id, source, enabled, display_name, username FROM principals WHERE enabled"
            ):
                principals_by_key[(row["type"], row["id"])] = dict(row)

            # Load group_members: group_id -> list[(type, member_id)]
            group_children: dict[str, list[tuple[str, str]]] = defaultdict(list)
            for row in await connection.fetch("SELECT group_id, type, member_id FROM group_members"):
                group_children[row["group_id"]].append((row["type"], row["member_id"]))

            # Load user_links: external_user -> list[platform_user] (only enabled platform users)
            ext_to_platform: dict[str, list[str]] = defaultdict(list)
            for row in await connection.fetch(
                "SELECT DISTINCT platform_user, external_user FROM user_links ORDER BY platform_user"
            ):
                if ("user", row["platform_user"]) in principals_by_key and principals_by_key[("user", row["platform_user"])]["source"] == "platform":
                    ext_to_platform[row["external_user"]].append(row["platform_user"])

            def expand_group_members(group_id: str) -> set[tuple[str, str]]:
                found: set[tuple[str, str]] = set()
                visited_groups: set[str] = {group_id}
                queue: deque[str] = deque([group_id])
                while queue:
                    gid = queue.popleft()
                    for mtype, mid in group_children.get(gid, ()):
                        if mtype == "group":
                            if mid not in visited_groups:
                                visited_groups.add(mid)
                                queue.append(mid)
                        elif (mtype, mid) in principals_by_key:
                            found.add((mtype, mid))
                return found

            # Map (principal_type, principal_id) -> grant_id -> grant_entry (direct/group grants on that OpenFGA user)
            direct_grants: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)
            direct_perms: dict[tuple[str, str], set[str]] = defaultdict(set)
            expired_skipped = 0

            for row in grant_rows:
                grant = dict(row)
                expires_at = grant["expires_at"]
                if expires_at is not None and now > expires_at:
                    expired_skipped += 1
                    continue
                perms = _applicable_permissions(
                    self.roles, grant["resource_type"], resource.type, list(grant["permissions"])
                )
                if not perms:
                    continue
                via = "direct" if grant["resource_type"] == resource.type else "space_inherited"

                if grant["subject_type"] == "group":
                    holders = expand_group_members(grant["subject_id"])
                elif (grant["subject_type"], grant["subject_id"]) in principals_by_key:
                    holders = {(grant["subject_type"], grant["subject_id"])}
                else:
                    holders = set()

                grant_entry = {
                    "grant_id": grant["id"],
                    "subject_type": grant["subject_type"],
                    "subject_id": grant["subject_id"],
                    "role": grant["role"],
                    "role_name": grant["role_name"],
                    "resource_type": grant["resource_type"],
                    "resource_id": grant["resource_id"],
                    "via": via,
                    "source": grant["source"],
                    "permissions": perms,
                    "expires_at": expires_at,
                }

                for htype, hid in holders:
                    direct_grants[(htype, hid)][grant["id"]] = grant_entry
                    direct_perms[(htype, hid)].update(perms)

            # Evaluate action qualification per OpenFGA principal first, then propagate qualified grants to linked platform users
            requires = (self.roles.permissions.get(action, {}).get("requires") or []) if action is not None else []
            principal_grants: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)

            for (htype, hid), gmap in direct_grants.items():
                if action is not None:
                    perms = direct_perms[(htype, hid)]
                    if action not in perms or any(req not in perms for req in requires):
                        continue
                    qualified = {gid: g for gid, g in gmap.items() if action in g["permissions"]}
                else:
                    qualified = gmap
                if not qualified:
                    continue

                principal_grants[(htype, hid)].update(qualified)
                if htype == "user" and principals_by_key[(htype, hid)]["source"] != "platform":
                    for platform_uid in ext_to_platform.get(hid, ()):
                        principal_grants[("user", platform_uid)].update(qualified)

            result_principals = []
            for (ptype, pid) in sorted(principal_grants.keys()):
                matched_grants = sorted(principal_grants[(ptype, pid)].values(), key=lambda item: item["grant_id"])
                info = principals_by_key[(ptype, pid)]
                result_principals.append(
                    {
                        "type": ptype,
                        "id": pid,
                        "display_name": _display_name(info),
                        "source": info["source"],
                        "grants": matched_grants,
                    }
                )

            notes: list[str] = []
            if expired_skipped:
                notes.append(f"{expired_skipped} expired grant(s) excluded")

            return {
                "resource": {"type": resource.type, "id": resource.id},
                "action": action,
                "principals": result_principals,
                "notes": notes,
            }

    async def _load_resource(self, connection, resource: ResourceRef) -> tuple[bool, str | None]:
        if resource.type == "agent":
            enabled = await connection.fetchval(
                "SELECT enabled FROM principals WHERE type='agent' AND id=$1", resource.id
            )
            return bool(enabled), None
        row = await connection.fetchrow(
            "SELECT parent FROM resources WHERE type=$1 AND id=$2", resource.type, resource.id
        )
        if row is None:
            return False, None
        return True, row["parent"]

    async def _load_subject(self, connection, subject: Subject) -> tuple[dict | None, str | None, bool]:
        if subject.type == "group":
            row = await connection.fetchrow("SELECT id, source, display_name FROM groups WHERE id=$1", subject.id)
            if row is None:
                return None, None, False
            return dict(row), row["display_name"], True
        row = await connection.fetchrow(
            "SELECT type, id, source, enabled, display_name, username FROM principals WHERE type=$1 AND id=$2",
            subject.type,
            subject.id,
        )
        if row is None:
            return None, None, False
        data = dict(row)
        return data, _display_name(data), bool(data["enabled"])
