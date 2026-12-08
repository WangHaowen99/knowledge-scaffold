"""What the evaluation part needs from the rest of onto-hub and from the consumer adapter.

``EvaluationRegistry`` is the smallest registry surface this part calls. The first three methods are those of
``RegistryPort`` (interfaces §1.1); ``create_request`` and ``publish_event`` are not in ``RegistryPort`` and are
asked of the registry (H1) here:

- ``create_request``: the storage behind ``POST /v1/packages/{pid}/requests`` (contract ontology-package/v1
  §6). Failed questions attributed to missing or ambiguous knowledge become requests of kind ``eval_fix``
  for the package's modeling workspace; see ``service.Evaluations.optimize`` for the body.
- ``publish_event``: an event on ``GET /v1/events`` (§10), here ``evaluation.updated``.

``EvaluationWorkspaces`` is the consumer adapter's ``POST /v1/evaluation-workspaces`` (consumer-agent/v1 §4).
The evaluation service imports and activates the version under test in the workspace it is given, and only
uses a workspace the user owns alone, so it is one the adapter never uses for sessions.

``PackageRefs`` names what the evaluation service fetches for a version through onto-hub's Hub-compatible
API (``hubcompat``).
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from onto_kit.caller import Caller
from onto_kit.delegation import Delegation


@runtime_checkable
class EvaluationRegistry(Protocol):
    async def get_package(self, package_id: str) -> dict | None: ...

    async def get_version(self, package_id: str, version: str) -> dict | None: ...

    async def role_of(self, caller: Caller, package_id: str) -> str | None: ...

    async def create_request(self, package_id: str, body: dict[str, Any], caller: Caller) -> dict: ...

    async def publish_event(self, type_: str, package_id: str, data: dict | None = None) -> None: ...


@runtime_checkable
class PackageRefs(Protocol):
    async def package_ref(self, package_id: str, version: str) -> dict[str, str]:
        """``{ontology_id, release_id, package_digest}`` of the version at the Hub-compatible API."""


@runtime_checkable
class EvaluationWorkspaces(Protocol):
    async def evaluation_workspace(self, delegation: Delegation, package_id: str) -> str:
        """The consumer engine workspace this user's evaluations of this package run in."""
