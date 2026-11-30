"""What the run orchestration needs from the rest of onto-hub.

``RegistryPort`` is the package registry (implemented by ``onto_hub.registry.port.Registry``). The shapes
are those of contract ontology-package/v1: a package object (§3), a version object (§3), entries like the
entry detail of §5 (without mapping), relations ``[{source, label, target}]`` with entry IDs, and the
``doc`` of a provenance item (§6).
"""

from __future__ import annotations

from typing import Any, Protocol

from onto_kit.caller import Caller
from onto_kit.delegation import Delegation


class RegistryPort(Protocol):
    async def get_package(self, package_id: str) -> dict | None: ...

    async def get_version(self, package_id: str, version: str) -> dict | None: ...

    async def current_version(self, package_id: str) -> str | None: ...

    async def create_package(self, *, name: str, description: str, owner: str,
                             extends: dict | None = None) -> dict: ...

    async def set_building(self, package_id: str, *, run_id: str | None, progress: dict | None) -> None: ...

    async def register_release(self, package_id: str, *, zip_bytes: bytes, origin: dict,
                               created_by: dict, delegation: Delegation | None = None) -> dict: ...

    def zip_path(self, package_id: str, version: str) -> str: ...

    async def entries(self, package_id: str, version: str) -> list[dict]: ...

    async def relations(self, package_id: str, version: str) -> list[dict]: ...

    async def resolve_anchor(self, package_id: str, anchor: str) -> dict | None: ...

    async def remember_material(self, package_id: str, *, path: str, source: dict) -> None: ...

    async def role_of(self, caller: Caller, package_id: str) -> str | None: ...

    async def note_session(self, package_id: str, version: str, *, session_id: str, agent: str) -> None: ...

    async def note_question(self, package_id: str, version: str, *, session_id: str) -> None: ...


# Roles on a package, weakest first (ontology-package/v1 §2).
ROLE_RANK = {"asker": 1, "builder": 2, "owner": 3}


def role_at_least(role: str | None, wanted: str) -> bool:
    return ROLE_RANK.get(role or "", 0) >= ROLE_RANK[wanted]


Json = dict[str, Any]
