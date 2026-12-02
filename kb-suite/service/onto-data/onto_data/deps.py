"""Process-wide state and the permission checks every route uses.

Who may do what (contract ontology-data/v1 §2):
- service keys: ``read`` (look at mappings, trial queries), ``manage`` (connectors, mapping edits, revisions),
  ``query`` (the data gateway, no user);
- delegation scopes: ``data:read`` grants ``read``, ``data:manage`` grants ``read`` and ``manage``;
- per package, onto-hub's role for the user: any role reads, ``builder`` and up edits the mapping (filling
  gaps and the draft), ``owner`` publishes a revision; tenant role ``onto-admin`` counts as owner;
- connectors: anyone with ``manage`` creates; the creator or an ``onto-admin`` changes and deletes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from onto_kit.caller import Access, Caller
from onto_kit.errors import ApiError

from .config import Settings
from .connectors.service import Connectors
from .hub import ADMIN_ROLE, ROLE_RANK, Hub
from .llm import Llm
from .store import Store

READ = "read"
MANAGE = "manage"
QUERY = "query"
CAPABILITIES = (READ, MANAGE, QUERY)
SCOPE_FOR = {READ: frozenset({"data:read", "data:manage"}), MANAGE: frozenset({"data:manage"})}
SCHEMA_TTL_S = 300.0


@dataclass
class State:
    settings: Settings
    store: Store
    access: Access
    connectors: Connectors
    hub: Hub
    llm: Llm
    jobs: dict[str, Any] = field(default_factory=dict)
    # distinct values of text columns, for recognising identifiers in query text
    values: dict[tuple[str, str, str], tuple[float, list[str]]] = field(default_factory=dict)
    _schemas: dict[str, tuple[float, float, dict[str, Any]]] = field(default_factory=dict)

    async def schema(self, item: dict[str, Any], *, refresh: bool = False) -> dict[str, Any]:
        """A connector's schema, cached for five minutes (and until the connector changes)."""
        cached = self._schemas.get(item["id"])
        fresh = cached is not None and time.monotonic() - cached[0] < SCHEMA_TTL_S
        if fresh and not refresh and cached[1] == item["updated_at"]:
            return cached[2]
        conn = self.connectors.connection(item)
        schema = await self.connectors.call(item["id"], conn.schema)
        self._schemas[item["id"]] = (time.monotonic(), item["updated_at"], schema)
        return schema

    def cached_schema(self, connector_id: str) -> dict[str, Any] | None:
        cached = self._schemas.get(connector_id)
        return cached[2] if cached else None

    def forget_schema(self, connector_id: str) -> None:
        self._schemas.pop(connector_id, None)

    def forget_package(self, package_id: str) -> None:
        """Drop what is held in memory for a package: roles from onto-hub, and running 「AI 自动配置」 jobs
        (left running, one would write its mapping set back). Schemas and column values are per connector."""
        self.hub.forget_package(package_id)
        for job in self.jobs.values():
            if job.package_id == package_id and not job.finished:
                job.stop("本体包已删除")


def state_of(request: Request) -> State:
    return request.app.state.onto_data


async def caller_of(request: Request) -> Caller:
    return await state_of(request).access.from_request(request)


def need(caller: Caller, capability: str) -> None:
    caller.require(capability)


def is_admin(caller: Caller) -> bool:
    return caller.has_role(ADMIN_ROLE)


async def package_role(state: State, caller: Caller, package_id: str) -> str | None:
    role, name = await state.hub.role_of(caller, package_id)
    if name:
        state.store.remember_package(package_id, name)
    return role


async def require_package(state: State, caller: Caller, package_id: str, minimum: str) -> str:
    """The caller's role on the package, at least ``minimum`` (asker < builder < owner).

    A service call without a user (onto-hub reading counts) passes for ``asker`` level only."""
    if not caller.user and not is_admin(caller):
        if minimum == "asker":
            return "service"
        raise ApiError("auth_required", "这个操作要以用户身份调用")
    role = await package_role(state, caller, package_id)
    if role is None or ROLE_RANK.get(role, 0) < ROLE_RANK[minimum]:
        words = {"asker": "查看", "builder": "修改映射", "owner": "发布修订版"}
        raise ApiError("forbidden", f"你在这个本体包上没有{words.get(minimum, minimum)}的权限")
    return role


def actor(caller: Caller) -> dict[str, str]:
    return {"id": caller.user or caller.key, "name": caller.name or caller.user or caller.key}
