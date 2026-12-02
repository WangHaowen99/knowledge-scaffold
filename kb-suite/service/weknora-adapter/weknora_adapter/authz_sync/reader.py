import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

import asyncpg


class User(NamedTuple):
    id: str
    active: bool
    email: str | None = None
    username: str | None = None


class Membership(NamedTuple):
    user: str
    tenant: int
    role: str
    status: str = "active"


class Library(NamedTuple):
    id: str
    tenant: int
    creator: str | None = None
    temporary: bool = False
    name: str | None = None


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
    name: str | None = None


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
    "memberships": """
        SELECT user_id, tenant_id, role, status FROM public.tenant_members
        WHERE deleted_at IS NULL AND status = 'active' ORDER BY tenant_id, user_id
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
    async def optional_column(connection, table: str, column: str) -> str:
        has_col = await connection.fetchval("SELECT has_column_privilege($1, $2, 'SELECT')", table, column)
        return column if has_col else "NULL::text"

    @staticmethod
    async def named_ids(connection, table):
        column = await Reader.optional_column(connection, table, "name")
        return dict(await connection.fetch(f"SELECT id, {column} FROM {table} WHERE deleted_at IS NULL ORDER BY id"))

    async def read(self) -> Snapshot:
        connection = await asyncpg.connect(**self.connection, timeout=10, command_timeout=30)
        try:
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                at = await connection.fetchval("SELECT transaction_timestamp()")
                tenants = await self.named_ids(connection, "public.tenants")
                organizations = await self.named_ids(connection, "public.organizations")
                username_col = await self.optional_column(connection, "public.users", "username")
                kb_name_col = await self.optional_column(connection, "public.knowledge_bases", "name")
                agent_name_col = await self.optional_column(connection, "public.custom_agents", "name")
                users = await connection.fetch(
                    f"SELECT id, is_active, email, {username_col} FROM public.users WHERE deleted_at IS NULL ORDER BY id"
                )
                libraries = await connection.fetch(
                    f"SELECT id, tenant_id, creator_id, is_temporary, {kb_name_col} FROM public.knowledge_bases "
                    "WHERE deleted_at IS NULL ORDER BY id"
                )
                agents = await connection.fetch(
                    f"SELECT id, tenant_id, config ->> 'kb_selection_mode', config -> 'knowledge_bases', {agent_name_col} "
                    "FROM public.custom_agents WHERE deleted_at IS NULL AND NOT is_builtin ORDER BY id, tenant_id"
                )
                rows = {name: await connection.fetch(query) for name, query in QUERIES.items()}
                return Snapshot(
                    at=at,
                    tenants=tuple(tenants),
                    users=tuple(User(*row) for row in users),
                    memberships=tuple(Membership(*row) for row in rows["memberships"]),
                    libraries=tuple(Library(*row) for row in libraries),
                    organizations=tuple(organizations),
                    org_members=tuple(OrgMember(*row) for row in rows["org_members"]),
                    shares=tuple(Share(*row) for row in rows["shares"]),
                    agent_shares=tuple(Share(*row) for row in rows["agent_shares"]),
                    agents=tuple(Agent(row[0], row[1], row[2], strings(row[3]), row[4]) for row in agents),
                    tenant_names=tenants,
                    organization_names=organizations,
                )
        finally:
            await connection.close(timeout=5)
