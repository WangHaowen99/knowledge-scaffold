from collections import defaultdict
from typing import NamedTuple
from uuid import uuid4

from fastapi import HTTPException

from .config import Caller
from .schemas import Delta, GrantInput

EXPIRY_ERROR = "只有 agent 主体支持 expires_at"


class GrantValues(NamedTuple):
    subject_type: str
    subject_id: str
    role: str
    resource_type: str
    resource_id: str
    expires_at: object
    note: object


def keyed(items, key):
    result = {}
    for item in items:
        identifier = key(item)
        if identifier in result:
            raise HTTPException(422, "duplicate snapshot identifier")
        result[identifier] = item
    return result


def difference(before, after):
    added = after.keys() - before.keys()
    deleted = before.keys() - after.keys()
    updated = {key for key in before.keys() & after.keys() if before[key] != after[key]}
    return added, updated, deleted


def counts(diff):
    return Delta(**dict(zip(("added", "updated", "deleted"), map(len, diff))))


def normalize_email(value):
    return (value.strip().lower() or None) if value else None


def preferred_email(principal):
    emails = principal.emails
    return normalize_email(
        next((entry.value for entry in emails if entry.primary), emails[0].value if emails else None)
    )


def automatic_pairs(principals):
    same_email = defaultdict(lambda: defaultdict(list))
    for row in principals:
        if row["email"]:
            same_email[row["email"]][row["source"]].append(row["id"])
    pairs = set()
    for sources in same_email.values():
        platform = sources.pop("platform", [])
        if len(platform) == 1:
            pairs.update((platform[0], users[0]) for users in sources.values() if len(users) == 1)
    return pairs


def check_expiration(grants: list[GrantInput], *, snapshot: bool = False):
    invalid = [grant for grant in grants if grant.expires_at is not None and grant.subject.type != "agent"]
    if invalid:
        detail = (
            {"message": EXPIRY_ERROR, "external_keys": [grant.external_key for grant in invalid]}
            if snapshot
            else EXPIRY_ERROR
        )
        raise HTTPException(422, detail)


class Sync:
    def __init__(self, store, roles, sources):
        self.store = store
        self.roles = roles
        self.sources = sources

    def source(self, caller: Caller, source: str):
        if caller.source is not None and caller.source != source:
            raise HTTPException(403, "outside caller source")
        if source not in self.sources:
            raise HTTPException(404, "unknown external source")
        return self.sources[source]

    def principal_scope(self, source, identifier):
        if not identifier.startswith(source.principal_prefix) or len(identifier) == len(source.principal_prefix):
            raise HTTPException(403, "principal ID is outside the source prefix")

    def resource_scope(self, source, kind, identifier):
        if kind == "agent":
            self.principal_scope(source, identifier)
        elif not identifier.startswith(source.resource_prefix) or len(identifier) == len(source.resource_prefix):
            raise HTTPException(403, "resource ID is outside the source prefix")

    def infer_resource_source(self, caller, resources):
        if caller.source is not None:
            return self.source(caller, caller.source)
        matches = [
            source
            for source in self.sources.values()
            if all(item.id.startswith(source.resource_prefix) for item in resources)
        ]
        if len(matches) != 1:
            raise HTTPException(422, "specify a single resource source with a source-bound key or a snapshot")
        return matches[0]

    async def resources(self, caller, resources, mode, source_id=None):
        if source_id is None and not resources:
            return Delta()
        source = (
            self.source(caller, source_id) if source_id is not None else self.infer_resource_source(caller, resources)
        )
        for resource in resources:
            self.resource_scope(source, resource.type, resource.id)
            if mode != "unregister" and resource.parent:
                self.resource_scope(source, "space", resource.parent)
        supplied = keyed(resources, lambda item: (item.type, item.id))
        async with self.store.mutation(caller.name, f"resources.{mode}", source.id) as connection:
            previous = {
                (row["type"], row["id"]): row["parent"]
                for row in await connection.fetch("SELECT type,id,parent FROM resources WHERE source=$1", source.id)
            }
            if mode == "unregister":
                desired = {key: parent for key, parent in previous.items() if key not in supplied}
            else:
                desired = {key: item.parent for key, item in supplied.items()}
                if mode == "register":
                    desired = previous | desired
            for (kind, _), parent in desired.items():
                invalid_space = kind == "space" and parent is not None
                invalid_kb = kind == "kb" and ("space", parent) not in desired
                if invalid_space or invalid_kb:
                    raise HTTPException(
                        422, "kb requires a registered parent space in the same source; spaces have no parent"
                    )
            delta = difference(previous, desired)
            added, updated, deleted = delta
            await connection.executemany(
                """INSERT INTO resources(type,id,parent,source) VALUES($1,$2,$3,$4)
                   ON CONFLICT(type,id) DO UPDATE SET parent=EXCLUDED.parent WHERE resources.source=EXCLUDED.source""",
                [(kind, identifier, desired[kind, identifier], source.id) for kind, identifier in added | updated],
            )
            await connection.executemany(
                "DELETE FROM grants WHERE resource_type=$1 AND resource_id=$2", sorted(deleted)
            )
            await connection.executemany("DELETE FROM resources WHERE type=$1 AND id=$2", sorted(deleted))
        return counts(delta)

    async def identity(self, caller, source_id, snapshot):
        source = self.source(caller, source_id)
        principals = {}
        for kind, entries in (("user", snapshot.users), ("agent", snapshot.agents)):
            for identifier, item in keyed(entries, lambda item: item.id).items():
                self.principal_scope(source, identifier)
                principals[kind, identifier] = (preferred_email(item), item.active, item.displayName, item.userName)
        groups = {}
        supplied_groups = keyed(snapshot.groups, lambda item: item.id)
        for identifier, group in supplied_groups.items():
            self.principal_scope(source, identifier)
            members = set()
            for member in group.members:
                self.principal_scope(source, member.value)
                key = (member.type.lower(), member.value)
                registered = key[1] in supplied_groups if key[0] == "group" else key in principals
                if not registered:
                    raise HTTPException(422, "member is missing from the identity snapshot")
                members.add(key)
            groups[identifier] = (group.displayName, members)
        self.validate_groups(groups)
        async with self.store.mutation(caller.name, "identity.snapshot", source_id) as connection:
            old_principals = {
                (row["type"], row["id"]): (row["email"], row["enabled"], row["display_name"], row["username"])
                for row in await connection.fetch("SELECT * FROM principals WHERE source=$1", source_id)
            }
            old_groups = {
                row["id"]: (row["display_name"], set())
                for row in await connection.fetch("SELECT * FROM groups WHERE source=$1", source_id)
            }
            for row in await connection.fetch(
                "SELECT gm.* FROM group_members gm JOIN groups g ON g.id=gm.group_id WHERE g.source=$1", source_id
            ):
                old_groups[row["group_id"]][1].add((row["type"], row["member_id"]))
            principal_delta = difference(old_principals, principals)
            group_delta = difference(old_groups, groups)
            await self.update_principals(connection, source_id, principals, principal_delta)
            await self.update_groups(connection, source_id, old_groups, groups, group_delta)
            subject_deletes = sorted(principal_delta[2]) + [("group", identifier) for identifier in group_delta[2]]
            await connection.executemany("DELETE FROM grants WHERE subject_type=$1 AND subject_id=$2", subject_deletes)
            await connection.executemany(
                "DELETE FROM grants WHERE resource_type='agent' AND resource_id=$1",
                [(identifier,) for kind, identifier in principal_delta[2] if kind == "agent"],
            )
            await self.reconcile_links(connection)
        total = tuple(
            set(first) | {("group", identifier) for identifier in second}
            for first, second in zip(principal_delta, group_delta)
        )
        return counts(total)

    @staticmethod
    def validate_groups(groups):
        remaining = {identifier: sum(kind == "group" for kind, _ in item[1]) for identifier, item in groups.items()}
        parents = defaultdict(list)
        for identifier, (_, members) in groups.items():
            for kind, member in members:
                if kind == "group":
                    parents[member].append(identifier)
        ready = [identifier for identifier, count in remaining.items() if count == 0]
        while ready:
            for parent in parents[ready.pop()]:
                remaining[parent] -= 1
                if remaining[parent] == 0:
                    ready.append(parent)
        if any(remaining.values()):
            raise HTTPException(422, "group membership contains a cycle")

    @staticmethod
    async def update_principals(connection, source, desired, delta):
        added, updated, deleted = delta
        await connection.executemany(
            """INSERT INTO principals(type,id,source,email,enabled,display_name,username) VALUES($1,$2,$3,$4,$5,$6,$7)
               ON CONFLICT(type,id) DO UPDATE SET email=EXCLUDED.email,enabled=EXCLUDED.enabled,
               display_name=EXCLUDED.display_name,username=EXCLUDED.username""",
            [(kind, identifier, source, *desired[kind, identifier]) for kind, identifier in added | updated],
        )
        await connection.executemany("DELETE FROM principals WHERE type=$1 AND id=$2", sorted(deleted))

    @staticmethod
    async def update_groups(connection, source, previous, desired, delta):
        added, updated, deleted = delta
        for identifier in sorted(added | updated):
            old_name, old_members = previous.get(identifier, (None, set()))
            name, members = desired[identifier]
            if identifier in added or name != old_name:
                await connection.execute(
                    "INSERT INTO groups VALUES($1,$2,$3) "
                    "ON CONFLICT(id) DO UPDATE SET display_name=EXCLUDED.display_name",
                    identifier,
                    source,
                    name,
                )
            await connection.executemany(
                "DELETE FROM group_members WHERE group_id=$1 AND type=$2 AND member_id=$3",
                [(identifier, *member) for member in old_members - members],
            )
            await connection.executemany(
                "INSERT INTO group_members VALUES($1,$2,$3)",
                [(identifier, *member) for member in members - old_members],
            )
        await connection.executemany("DELETE FROM groups WHERE id=$1", [(identifier,) for identifier in deleted])

    async def reconcile_links(self, connection):
        users = await connection.fetch("SELECT id,source,email FROM principals WHERE type='user' AND email IS NOT NULL")
        desired = automatic_pairs(users)
        previous = {
            (row["platform_user"], row["external_user"]): row["id"]
            for row in await connection.fetch("SELECT * FROM user_links WHERE method='email_auto'")
        }
        await connection.executemany(
            "DELETE FROM user_links WHERE id=$1", [(previous[key],) for key in previous.keys() - desired]
        )
        await connection.executemany(
            "INSERT INTO user_links(id,platform_user,external_user,method) VALUES($1,$2,$3,'email_auto')",
            [(uuid4().hex, *pair) for pair in desired - previous.keys()],
        )

    async def platform_users(self, caller, users):
        if caller.source != "platform":
            raise HTTPException(403, "platform identity requires a platform-bound caller")
        async with self.store.read() as (connection, _):
            previous = {
                ("user", row["id"]): (row["email"], row["enabled"], row["display_name"], row["username"])
                for row in await connection.fetch("SELECT * FROM principals WHERE source='platform'")
            }
            desired = previous | {
                ("user", identifier): (normalize_email(user.email), user.active, None, identifier)
                for identifier, user in users.items()
            }
            added, updated, deleted = difference(previous, desired)
            if not (added or updated or deleted):
                all_users = await connection.fetch(
                    "SELECT id,source,email FROM principals WHERE type='user' AND email IS NOT NULL"
                )
                desired_links = automatic_pairs(all_users)
                link_rows = await connection.fetch(
                    "SELECT platform_user,external_user FROM user_links WHERE method='email_auto'"
                )
                previous_links = {(row["platform_user"], row["external_user"]) for row in link_rows}
                if desired_links == previous_links:
                    return Delta()
        async with self.store.mutation(caller.name, "identity.platform_users", "platform") as connection:
            previous = {
                ("user", row["id"]): (row["email"], row["enabled"], row["display_name"], row["username"])
                for row in await connection.fetch("SELECT * FROM principals WHERE source='platform'")
            }
            desired = previous | {
                ("user", identifier): (normalize_email(user.email), user.active, None, identifier)
                for identifier, user in users.items()
            }
            added, updated, deleted = difference(previous, desired)
            await self.update_principals(connection, "platform", desired, (added, updated, deleted))
            await self.reconcile_links(connection)
            return Delta(added=len(added), updated=len(updated), deleted=len(deleted))

    async def get_principal(self, caller, kind, identifier):
        if caller.source and caller.source != "platform":
            self.principal_scope(self.source(caller, caller.source), identifier)
        async with self.store.read() as (connection, _):
            if kind == "group":
                row = await connection.fetchrow("SELECT * FROM groups WHERE id=$1", identifier)
            else:
                row = await connection.fetchrow("SELECT * FROM principals WHERE type=$1 AND id=$2", kind, identifier)
            if not row or caller.source and caller.source != row["source"]:
                raise HTTPException(404, "identity not found")
            response = {"id": row["id"], "displayName": row["display_name"]}
            if kind == "group":
                members = await connection.fetch(
                    "SELECT type,member_id FROM group_members WHERE group_id=$1 ORDER BY type,member_id", identifier
                )
                response["members"] = [{"type": item["type"], "value": item["member_id"]} for item in members]
            else:
                response.update(
                    userName=row["username"],
                    active=row["enabled"],
                    emails=[{"value": row["email"], "primary": True}] if row["email"] else [],
                )
            return response

    async def list_roles(self, caller):
        async with self.store.read() as (connection, _):
            rows = await connection.fetch(
                "SELECT * FROM roles WHERE $1::text IS NULL OR source IS NULL OR source=$1 ORDER BY id",
                caller.source,
            )
            return [dict(row) for row in rows]

    async def put_role(self, caller, identifier, role):
        permissions = self.roles.validate_custom(role.resource_type, role.permissions)
        if caller.source is not None:
            self.source(caller, caller.source)
        async with self.store.mutation(caller.name, "role.put", identifier) as connection:
            existing = await connection.fetchrow("SELECT * FROM roles WHERE id=$1", identifier)
            outside_source = caller.source is not None and caller.source != existing["source"] if existing else False
            if existing and (existing["preset"] or outside_source):
                raise HTTPException(403, "role is read-only or outside caller source")
            if existing and existing["resource_type"] != role.resource_type:
                used = await connection.fetchval("SELECT EXISTS(SELECT 1 FROM grants WHERE role=$1)", identifier)
                if used:
                    raise HTTPException(409, "cannot change the resource type of a role in use")
            source = existing["source"] if existing else caller.source
            row = await connection.fetchrow(
                """INSERT INTO roles(id,name,resource_type,permissions,source,preset) VALUES($1,$1,$2,$3,$4,FALSE)
                   ON CONFLICT(id) DO UPDATE SET
                   resource_type=EXCLUDED.resource_type,permissions=EXCLUDED.permissions RETURNING *""",
                identifier,
                role.resource_type,
                permissions,
                source,
            )
            return dict(row)

    async def validate_grant(self, connection, caller, source, grant):
        platform_subject = caller.source is None and grant.subject.type == "user" and ":" not in grant.subject.id
        if not platform_subject:
            self.principal_scope(source, grant.subject.id)
        self.resource_scope(source, grant.resource.type, grant.resource.id)
        if grant.subject.type == "group":
            subject_source = await connection.fetchval("SELECT source FROM groups WHERE id=$1", grant.subject.id)
        else:
            subject_source = await connection.fetchval(
                "SELECT source FROM principals WHERE type=$1 AND id=$2", grant.subject.type, grant.subject.id
            )
        table = "principals" if grant.resource.type == "agent" else "resources"
        resource_source = await connection.fetchval(
            f"SELECT source FROM {table} WHERE type=$1 AND id=$2", grant.resource.type, grant.resource.id
        )
        expected_source = "platform" if platform_subject else source.id
        if subject_source != expected_source or resource_source != source.id:
            raise HTTPException(422, "grant subject or resource is not registered in the source")
        role = await connection.fetchrow("SELECT * FROM roles WHERE id=$1", grant.role)
        if (
            not role
            or role["source"] not in (None, source.id)
            or role["resource_type"] not in (None, grant.resource.type)
        ):
            raise HTTPException(422, "role is not available for this resource")
        if not any(self.roles.relation(name, grant.resource.type, "grant") for name in role["permissions"]):
            raise HTTPException(422, "role has no applicable permissions for this resource")
        return role

    @staticmethod
    def grant_values(grant) -> GrantValues:
        return GrantValues(
            grant.subject.type,
            grant.subject.id,
            grant.role,
            grant.resource.type,
            grant.resource.id,
            grant.expires_at,
            grant.note,
        )

    @staticmethod
    async def write_grant(connection, identifier, source, external_key, values):
        return await connection.fetchrow(
            """INSERT INTO grants(id,source,external_key,subject_type,subject_id,role,resource_type,resource_id,
                                  expires_at,note)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT(id) DO UPDATE SET subject_type=$4,
               subject_id=$5,role=$6,resource_type=$7,resource_id=$8,expires_at=$9,note=$10 RETURNING *""",
            identifier,
            source,
            external_key,
            *values,
        )

    @staticmethod
    def grant_response(row, role_name):
        return {
            "id": row["id"],
            "role_name": role_name,
            "subject": {"type": row["subject_type"], "id": row["subject_id"]},
            "resource": {"type": row["resource_type"], "id": row["resource_id"]},
            **{key: row[key] for key in ("role", "source", "external_key", "expires_at", "note")},
        }

    async def add_grant(self, caller, grant):
        check_expiration([grant])
        source_id = grant.source or caller.source
        if source_id is None:
            raise HTTPException(422, "source is required for an unbound caller")
        source = self.source(caller, source_id)
        async with self.store.mutation(caller.name, "grant.create", source_id) as connection:
            role = await self.validate_grant(connection, caller, source, grant)
            if grant.external_key is not None and await connection.fetchval(
                "SELECT id FROM grants WHERE source=$1 AND external_key=$2",
                source_id,
                grant.external_key,
            ):
                raise HTTPException(409, "external_key already exists for this source")
            row = await self.write_grant(
                connection, uuid4().hex, source_id, grant.external_key, self.grant_values(grant)
            )
            return self.grant_response(row, role["name"])

    async def grant_snapshot(self, caller, source_id, grants):
        source = self.source(caller, source_id)
        check_expiration(grants, snapshot=True)
        supplied = keyed(grants, lambda grant: grant.external_key)
        desired = {key: self.grant_values(grant) for key, grant in supplied.items()}
        async with self.store.mutation(caller.name, "grant.snapshot", source_id) as connection:
            for grant in grants:
                await self.validate_grant(connection, caller, source, grant)
            rows = await connection.fetch("SELECT * FROM grants WHERE source=$1", source_id)
            ids = {row["external_key"]: row["id"] for row in rows if row["external_key"] is not None}
            unkeyed_ids = [row["id"] for row in rows if row["external_key"] is None]
            fields = ("subject_type", "subject_id", "role", "resource_type", "resource_id", "expires_at", "note")
            previous = {
                row["external_key"]: tuple(row[field] for field in fields)
                for row in rows
                if row["external_key"] is not None
            }
            delta = difference(previous, desired)
            added, updated, deleted = delta
            await connection.executemany(
                "DELETE FROM grants WHERE id=$1",
                [(identifier,) for identifier in [*unkeyed_ids, *(ids[key] for key in deleted)]],
            )
            for key in added | updated:
                await self.write_grant(
                    connection, ids[key] if key in ids else uuid4().hex, source_id, key, desired[key]
                )
            await self.store.prune_roles(connection, source_id)
        result = counts(delta)
        result.deleted += len(unkeyed_ids)
        return result

    async def delete_grant(self, caller, identifier):
        async with self.store.mutation(caller.name, "grant.delete", identifier) as connection:
            source = await connection.fetchval("SELECT source FROM grants WHERE id=$1", identifier)
            if source is None:
                raise HTTPException(404, "grant not found")
            self.source(caller, source)
            await connection.execute("DELETE FROM grants WHERE id=$1", identifier)

    async def list_grants(self, caller, source, subject, resource):
        source = source or caller.source
        if source:
            self.source(caller, source)
        async with self.store.read() as (connection, _):
            rows = await connection.fetch(
                """SELECT grants.*, roles.name AS role_name FROM grants JOIN roles ON roles.id=grants.role
                   WHERE ($1::text IS NULL OR grants.source=$1)
                   AND ($2::text IS NULL OR subject_type||':'||subject_id=$2 OR subject_id=$2)
                   AND ($3::text IS NULL OR grants.resource_type||':'||resource_id=$3 OR resource_id=$3)
                   ORDER BY grants.id""",
                source,
                subject,
                resource,
            )
            return [self.grant_response(row, row["role_name"]) for row in rows]

    async def patch_agent(self, caller, identifier, enabled):
        if caller.source:
            self.principal_scope(self.source(caller, caller.source), identifier)
        async with self.store.mutation(caller.name, "agent.patch", identifier) as connection:
            row = await connection.fetchrow("SELECT source FROM principals WHERE type='agent' AND id=$1", identifier)
            if row is None:
                raise HTTPException(404, "agent not found")
            self.source(caller, row["source"])
            await connection.execute(
                "UPDATE principals SET enabled=$2 WHERE type='agent' AND id=$1", identifier, enabled
            )
        return {"id": identifier, "enabled": enabled}

    async def links(self, caller):
        if caller.source:
            self.source(caller, caller.source)
        async with self.store.read() as (connection, _):
            rows = await connection.fetch(
                """SELECT links.* FROM user_links links WHERE $1::text IS NULL OR
                   starts_with(external_user,$1) ORDER BY id""",
                self.sources[caller.source].principal_prefix if caller.source else None,
            )
            return [dict(row) for row in rows]

    async def add_link(self, caller, link):
        if caller.source:
            raise HTTPException(403, "manual links require an unbound admin")
        async with self.store.mutation(caller.name, "link.create", "platform") as connection:
            if (
                await connection.fetchval(
                    "SELECT source FROM principals WHERE type='user' AND id=$1", link.platform_user
                )
                != "platform"
            ):
                raise HTTPException(422, "platform user not registered")
            source = await connection.fetchval(
                "SELECT source FROM principals WHERE type='user' AND id=$1", link.external_user
            )
            if source not in self.sources:
                raise HTTPException(422, "external user not registered")
            row = await connection.fetchrow(
                """INSERT INTO user_links(id,platform_user,external_user,method) VALUES($1,$2,$3,'manual')
                   ON CONFLICT(platform_user,external_user,method) DO UPDATE SET method=EXCLUDED.method RETURNING *""",
                uuid4().hex,
                link.platform_user,
                link.external_user,
            )
            return dict(row)

    async def delete_link(self, caller, identifier):
        if caller.source:
            raise HTTPException(403, "deleting a link requires an unbound admin")
        async with self.store.mutation(caller.name, "link.delete", identifier) as connection:
            removed = await connection.fetchval("DELETE FROM user_links WHERE id=$1 RETURNING id", identifier)
            if not removed:
                raise HTTPException(404, "link not found")
