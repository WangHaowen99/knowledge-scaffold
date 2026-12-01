"""Who is calling: service key (which program) and delegation token (for whom).

Capabilities ``read``/``write``/``manage`` come from the service key; a delegation token narrows them with
the scopes ``onto:read``/``onto:write``/``onto:manage`` (contract ontology-package/v1 §2). The user's role on
a package narrows them again; that check lives in ``registry.access``.
"""

from __future__ import annotations

import os
from typing import Mapping

from fastapi import Request
from onto_kit.caller import Access, Caller
from onto_kit.delegation import Verifier
from onto_kit.keys import KeyRing, parse_keys

from .clients.data import answering_onto_data
from .config import Settings

READ, WRITE, MANAGE = "read", "write", "manage"
CAPABILITIES = (READ, WRITE, MANAGE)
# the name of onto-data's key in ONTOHUB_KEYS
DATA_SERVICE_KEY = "data"
SCOPE_FOR = {
    READ: frozenset({"onto:read"}),
    WRITE: frozenset({"onto:write"}),
    MANAGE: frozenset({"onto:manage"}),
}


def build_access(settings: Settings, env: Mapping[str, str] | None = None,
                 verifier: Verifier | None = None) -> Access:
    """``verifier`` is injected by tests; production builds it from the JWKS URL when trust is on."""
    keys = KeyRing(parse_keys(settings.keys, CAPABILITIES, os.environ if env is None else env))
    if verifier is None and settings.trust_mode != "off":
        verifier = Verifier(settings.trust_jwks_url, settings.trust_issuer, settings.trust_audience)
    return Access(keys=keys, mode=settings.trust_mode, verifier=verifier,
                  required_keys=settings.required_keys(), tenant=settings.tenant, scope_for=SCOPE_FOR)


async def caller(request: Request) -> Caller:
    """The caller of this request, resolved once per request."""
    found = request.scope.get("ontohub.caller")
    if found is None:
        found = await request.app.state.access.from_request(request)
        request.scope["ontohub.caller"] = found
    if found.key == DATA_SERVICE_KEY:
        answering_onto_data()
    return found


def need(capability: str):
    """Dependency: the key (narrowed by the token) must grant ``capability``."""

    async def dependency(request: Request) -> Caller:
        found = await caller(request)
        found.require(capability)
        return found

    return dependency
