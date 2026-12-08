from collections import defaultdict
from enum import IntEnum

from .identifiers import user_id
from .reader import Snapshot


class Grade(IntEnum):
    NONE = 0
    VIEW = 1
    READ = 2


class Reference:
    def __init__(self, snapshot: Snapshot):
        self.snapshot = snapshot
        self.tenants = set(snapshot.tenants)
        active_users = {row.id for row in snapshot.users if row.active}
        self.contexts = defaultdict(set)
        for member in snapshot.memberships:
            if (
                member.tenant in self.tenants
                and member.user in active_users
                and member.role in {"owner", "admin", "contributor", "viewer"}
            ):
                self.contexts[member.user].add(member.tenant)
        self.libraries = {row.id: row.tenant for row in snapshot.libraries if row.tenant in self.tenants}
        org_roles = defaultdict(dict)
        for row in snapshot.org_members:
            if row.tenant in self.tenants and row.role in {"viewer", "editor", "admin"}:
                org_roles[row.org][row.tenant] = row.role
        organizations = set(snapshot.organizations)
        self.direct = defaultdict(list)
        for share in snapshot.shares:
            if (
                share.org in organizations
                and self.libraries.get(share.item) == share.source
                and share.source in org_roles[share.org]
            ):
                self.direct[share.item].append(share)
        self.org_roles = org_roles
        self.reachable_agents = defaultdict(set)
        catalog = {(agent.tenant, agent.id): agent for agent in snapshot.agents}
        for share in snapshot.agent_shares:
            identity = (share.source, share.item)
            if identity not in catalog or share.org not in organizations or share.source not in org_roles[share.org]:
                continue
            for receiver in org_roles[share.org].keys() - {share.source}:
                self.reachable_agents[receiver].add(catalog[identity])

    def in_workspace(self, tenant: int, library: str) -> Grade:
        owner = self.libraries.get(library)
        if owner is None:
            return Grade.NONE
        if owner == tenant:
            return Grade.READ
        roles = {"viewer", "editor", "admin"}
        if any(share.permission in roles and tenant in self.org_roles[share.org] for share in self.direct[library]):
            return Grade.READ
        if any(
            agent.tenant == owner and (agent.mode == "all" or (agent.mode == "selected" and library in agent.libraries))
            for agent in self.reachable_agents[tenant]
        ):
            return Grade.READ
        return Grade.NONE

    def user(self, user: str, library: str) -> Grade:
        return max((self.in_workspace(tenant, library) for tenant in self.contexts[user]), default=Grade.NONE)

    def pairs(self):
        for user in self.snapshot.users:
            for library in self.libraries:
                yield "user", user_id(user.id), library, self.user(user.id, library)
