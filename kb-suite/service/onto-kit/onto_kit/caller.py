"""Who is calling (service key) and for whom (delegation token).

Modes, as in kb-gateway (``KBGW_TRUST_MODE``):
- ``off``: tokens are ignored; the user is ``X-User-Id`` or ``local`` (single-user deployments, tests).
- ``optional``: a token is verified when present; without one the call is anonymous (no user).
- ``required``: calls with the keys in ``required_keys`` must carry a token.

A call's effective scopes = the key's capabilities mapped to scopes ∩ the token's scopes (when a token
is present). Per-resource roles (a package's owner/builder/asker) are checked by each service.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from fastapi import Request

from .delegation import DELEGATION_HEADER, Delegation, Verifier
from .errors import ApiError
from .keys import KeyRing, bearer

MODES = ("off", "optional", "required")
LOCAL_USER = "local"


@dataclass(frozen=True)
class Caller:
    key: str
    capabilities: frozenset[str]
    user: str | None
    tenant: str
    name: str = ""
    groups: tuple[str, ...] = ()
    roles: tuple[str, ...] = ()
    delegation: Delegation | None = None
    trace: str = ""

    def require(self, capability: str) -> None:
        if capability not in self.capabilities:
            raise ApiError("forbidden", f"调用方 {self.key!r} 没有 {capability!r} 权限")

    def require_user(self) -> str:
        if not self.user:
            raise ApiError("auth_required", "这个操作要以用户身份调用")
        return self.user

    def has_role(self, role: str) -> bool:
        return role in self.roles

    def principals(self) -> set[str]:
        """``user:<id>`` and ``group:<id>`` entries an ACL can name."""
        out = {f"group:{g}" for g in self.groups}
        if self.user:
            out.add(f"user:{self.user}")
        return out


@dataclass
class Access:
    keys: KeyRing
    mode: str = "off"
    verifier: Verifier | None = None
    required_keys: frozenset[str] = frozenset()
    tenant: str = "default"
    # capability -> the delegation scopes that grant it; a capability absent here needs no scope
    scope_for: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"trust mode must be one of {', '.join(MODES)}")
        if self.mode != "off" and self.verifier is None:
            raise ValueError("a trust mode other than off needs a JWKS URL")

    async def caller(self, headers: Mapping[str, str]) -> Caller:
        key = self.keys.authenticate(bearer(headers))
        if self.mode == "off":
            user = (headers.get("x-user-id") or LOCAL_USER).strip() or LOCAL_USER
            return Caller(key=key.name, capabilities=key.capabilities, user=user, tenant=self.tenant,
                          name=user, roles=("onto-admin",) if user == LOCAL_USER else ())
        token = headers.get(DELEGATION_HEADER)
        if not token:
            if self.mode == "required" and key.name in self.required_keys:
                raise ApiError("auth_required", "这个调用要带委托令牌")
            return Caller(key=key.name, capabilities=key.capabilities, user=None, tenant=self.tenant)
        if self.verifier is None:
            raise ApiError("internal", "委托令牌校验未配置")
        delegation = await self.verifier.verify(token)
        granted = {cap for cap in key.capabilities
                   if cap not in self.scope_for or self.scope_for[cap] & delegation.scopes}
        return Caller(key=key.name, capabilities=frozenset(granted), user=delegation.user,
                      tenant=delegation.tenant, name=delegation.name or delegation.user,
                      groups=delegation.groups, roles=delegation.roles, delegation=delegation,
                      trace=delegation.trace)

    async def from_request(self, request: Request) -> Caller:
        return await self.caller({k.lower(): v for k, v in request.headers.items()})
