import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

import asyncpg


class User(NamedTuple):
    id: str
    active: bool
    email: str | None = None


class Membership(NamedTuple):
    user: str
    tenant: int
    role: str


class Library(NamedTuple):
    id: str
    tenant: int
    creator: str | None = None
    temporary: bool = False


class OrgMember(NamedTuple):
    org: str
    tenant: int
    role: str


class Share(NamedTuple):
    id: str
    item: str
    org: str
    source: int
    permission: str


class Agent(NamedTuple):
    id: str
    tenant: int
    mode: str | None
    libraries: tuple[str, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    at: datetime
    tenants: tuple[int, ...] = ()
    users: tuple[User, ...] = ()
    memberships: tuple[Membership, ...] = ()
    libraries: tuple[Library, ...] = ()
    organizations: tuple[str, ...] = ()
    org_members: tuple[OrgMember, ...] = ()
    shares: tuple[Share, ...] = ()
    agent_shares: tuple[Share, ...] = ()
    agents: tuple[Agent, ...] = ()
    tenant_names: dict[int, str | None] = field(default_factory=dict)
    organization_names: dict[str, str | None] = field(default_factory=dict)


QUERIES = {
    "users": "SELECT id, is_active, email FROM public.users WHERE deleted_at IS NULL ORDER BY id",
    "memberships": """
        SELECT user_id, tenant_id, role FROM public.tenant_members
        WHERE deleted_at IS NULL AND status = 'active' ORDER BY tenant_id, user_id
    """,
    "libraries": """
        SELECT id, tenant_id, creator_id, is_temporary FROM public.knowledge_bases
        WHERE deleted_at IS NULL ORDER BY id
    """,
    "org_members": "SELECT organization_id, tenant_id, role FROM public.organization_tenant_members ORDER BY 1, 2",
    "shares": """
        SELECT id, knowledge_base_id, organization_id, source_tenant_id, permission FROM public.kb_shares
        WHERE deleted_at IS NULL ORDER BY id
    """,
    "agent_shares": """
        SELECT id, agent_id, organization_id, source_tenant_id, permission FROM public.agent_shares
        WHERE deleted_at IS NULL ORDER BY id
    """,
    "agents": """
        SELECT id, tenant_id, config ->> 'kb_selection_mode', config -> 'knowledge_bases'
        FROM public.custom_agents WHERE deleted_at IS NULL AND NOT is_builtin
        ORDER BY id, tenant_id
    """,
}


def strings(value: str | None) -> tuple[str, ...]:
    values = json.loads(value) if value else None
    if values is None:
        return ()
    if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
        raise ValueError("invalid authorization string array")
    return tuple(values)


class Reader:
    def __init__(self, connection: dict):
        self.connection = connection

    @staticmethod
    async def named_ids(connection, table):
        has_name = await connection.fetchval("SELECT has_column_privilege($1, 'name', 'SELECT')", table)
        column = "name" if has_name else "NULL::text"
        return dict(await connection.fetch(f"SELECT id, {column} FROM {table} WHERE deleted_at IS NULL ORDER BY id"))

    async def read(self) -> Snapshot:
        connection = await asyncpg.connect(**self.connection, timeout=10, command_timeout=30)
        try:
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                at = await connection.fetchval("SELECT transaction_timestamp()")
                tenants = await self.named_ids(connection, "public.tenants")
                organizations = await self.named_ids(connection, "public.organizations")
                rows = {name: await connection.fetch(query) for name, query in QUERIES.items()}
                return Snapshot(
                    at=at,
                    tenants=tuple(tenants),
                    users=tuple(User(*row) for row in rows["users"]),
                    memberships=tuple(Membership(*row) for row in rows["memberships"]),
                    libraries=tuple(Library(*row) for row in rows["libraries"]),
                    organizations=tuple(organizations),
                    org_members=tuple(OrgMember(*row) for row in rows["org_members"]),
                    shares=tuple(Share(*row) for row in rows["shares"]),
                    agent_shares=tuple(Share(*row) for row in rows["agent_shares"]),
                    agents=tuple(Agent(row[0], row[1], row[2], strings(row[3])) for row in rows["agents"]),
                    tenant_names=tenants,
                    organization_names=organizations,
                )
        finally:
            await connection.close(timeout=5)
