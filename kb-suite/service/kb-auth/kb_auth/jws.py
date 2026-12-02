"""Compact JWS with Ed25519 (RFC 8037 "EdDSA"), the only algorithm the swarm-trust contract allows.

Signing and verification are a few lines on top of ``cryptography``; no JWT library is needed,
and refusing every other ``alg`` value rules out algorithm-confusion attacks by construction.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

ALG = "EdDSA"
# clock skew tolerated between the signer and the verifier
LEEWAY_S = 30


class JwsError(ValueError):
    pass


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except (ValueError, TypeError) as exc:
        raise JwsError("bad base64url") from exc


def _raw_public(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id(key: Ed25519PublicKey) -> str:
    """RFC 7638 thumbprint of the OKP key, so the kid is derived from the key and never configured."""
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": b64url(_raw_public(key))},
                           separators=(",", ":"), sort_keys=True)
    return b64url(hashlib.sha256(canonical.encode("ascii")).digest())


def public_jwk(key: Ed25519PublicKey) -> dict[str, str]:
    return {"kty": "OKP", "crv": "Ed25519", "x": b64url(_raw_public(key)), "kid": key_id(key), "alg": ALG, "use": "sig"}


@dataclass(frozen=True)
class SigningKey:
    private: Ed25519PrivateKey

    @property
    def public(self) -> Ed25519PublicKey:
        return self.private.public_key()

    @property
    def kid(self) -> str:
        return key_id(self.public)

    def jwks(self) -> dict[str, list[dict[str, str]]]:
        return {"keys": [public_jwk(self.public)]}

    def sign(self, claims: Mapping[str, Any], typ: str = "JWT") -> str:
        header = {"alg": ALG, "typ": typ, "kid": self.kid}
        signing_input = ".".join(
            b64url(json.dumps(part, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
            for part in (header, dict(claims))
        )
        return signing_input + "." + b64url(self.private.sign(signing_input.encode("ascii")))

    @classmethod
    def load_or_create(cls, path: Path) -> "SigningKey":
        """The key file is created once with mode 0600 and reused on every start."""
        if path.exists():
            private = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if not isinstance(private, Ed25519PrivateKey):
                raise JwsError(f"{path} is not an Ed25519 private key")
            return cls(private)
        path.parent.mkdir(parents=True, exist_ok=True)
        private = Ed25519PrivateKey.generate()
        pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(pem)
        return cls(private)


def parse_jwks(data: Mapping[str, Any]) -> dict[str, Ed25519PublicKey]:
    keys = {}
    for jwk in data.get("keys") or []:
        if not isinstance(jwk, Mapping) or jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
            continue
        public = Ed25519PublicKey.from_public_bytes(b64url_decode(str(jwk.get("x") or "")))
        keys[str(jwk.get("kid") or key_id(public))] = public
    return keys


def verify(token: str, keys: Mapping[str, Ed25519PublicKey], *, issuer: str, audience: str,
           now: float | None = None) -> dict[str, Any]:
    """Return the claims of a token signed by one of ``keys`` for ``audience``; raise JwsError otherwise."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise JwsError("not a compact JWS")
    try:
        header = json.loads(b64url_decode(parts[0]))
        claims = json.loads(b64url_decode(parts[1]))
    except ValueError as exc:  # UnicodeDecodeError is a ValueError
        raise JwsError("bad token encoding") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise JwsError("bad token encoding")
    if header.get("alg") != ALG:
        raise JwsError("unsupported alg")
    key = keys.get(str(header.get("kid") or ""))
    if key is None:
        raise JwsError("unknown signing key")
    try:
        key.verify(b64url_decode(parts[2]), f"{parts[0]}.{parts[1]}".encode("ascii"))
    except InvalidSignature as exc:
        raise JwsError("bad signature") from exc
    now = time.time() if now is None else now
    if claims.get("iss") != issuer:
        raise JwsError("wrong issuer")
    aud = claims.get("aud")
    if audience not in (aud if isinstance(aud, list) else [aud]):
        raise JwsError("wrong audience")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or now > exp + LEEWAY_S:
        raise JwsError("expired")
    nbf = claims.get("nbf", claims.get("iat"))
    if isinstance(nbf, (int, float)) and now + LEEWAY_S < nbf:
        raise JwsError("not yet valid")
    return claims
