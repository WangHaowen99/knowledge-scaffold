"""Test helpers: mint delegation tokens with a throwaway Ed25519 key (never used outside tests)."""

from __future__ import annotations

import base64
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .delegation import DELEGATION_TYP, Verifier, key_id


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@dataclass
class TokenMinter:
    issuer: str = "swarm"
    private_key: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)

    @property
    def kid(self) -> str:
        return key_id(self.private_key.public_key())

    def verifier(self, audience: str, clock=time.time) -> Verifier:
        return Verifier("", self.issuer, audience, keys={self.kid: self.private_key.public_key()}, clock=clock)

    def mint(self, *, audience: str, user: str = "u1", tenant: str = "default", actor: str = "plugin:test",
             scope: str = "", ttl: int = 600, groups: list[str] | None = None, roles: list[str] | None = None,
             session: str = "", now: float | None = None, typ: str = DELEGATION_TYP, **extra: Any) -> str:
        now = time.time() if now is None else now
        header = {"alg": "EdDSA", "typ": typ, "kid": self.kid}
        claims = {"iss": self.issuer, "aud": audience, "sub": user, "tenant": tenant, "name": user,
                  "act": {"sub": actor}, "scope": scope, "groups": groups or [], "roles": roles or [],
                  "sid": session, "trace": uuid.uuid4().hex, "iat": int(now), "exp": int(now + ttl),
                  "gnt": int(now + 3600), "jti": uuid.uuid4().hex, **extra}
        signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
        signature = self.private_key.sign(signing_input.encode("ascii"))
        return f"{signing_input}.{_b64(signature)}"
