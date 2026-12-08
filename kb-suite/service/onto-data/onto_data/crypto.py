"""Connector secrets at rest: AES-256-GCM with the master key from ``ONTODATA_SECRET_KEY``.

Each value gets a fresh 96-bit nonce; the connector ID is the associated data, so a ciphertext copied to
another connector does not decrypt. Stored form: ``v1:<base64(nonce || ciphertext || tag)>``.
"""

from __future__ import annotations

import base64
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "v1:"
NONCE_BYTES = 12
KEY_BYTES = 32


class SecretError(ValueError):
    pass


def parse_master_key(value: str) -> bytes:
    """32 bytes given as base64 (44 chars) or hex (64 chars)."""
    text = (value or "").strip()
    if not text:
        raise SecretError("ONTODATA_SECRET_KEY is not set")
    candidates: list[bytes] = []
    try:
        candidates.append(bytes.fromhex(text))
    except ValueError:
        pass
    try:
        candidates.append(base64.b64decode(text, validate=True))
    except ValueError:
        pass
    for raw in candidates:
        if len(raw) == KEY_BYTES:
            return raw
    raise SecretError("ONTODATA_SECRET_KEY must be 32 bytes, base64 or hex encoded")


class SecretBox:
    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != KEY_BYTES:
            raise SecretError("the master key must be 32 bytes")
        self._aead = AESGCM(master_key)  # NOSONAR(S4787) AES-256-GCM, fresh random nonce per value

    def seal(self, secrets: dict[str, str], *, context: str) -> str:
        nonce = os.urandom(NONCE_BYTES)
        plain = json.dumps(secrets, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sealed = self._aead.encrypt(nonce, plain, context.encode("utf-8"))
        return PREFIX + base64.b64encode(nonce + sealed).decode("ascii")

    def unseal(self, token: str, *, context: str) -> dict[str, str]:
        if not token:
            return {}
        if not token.startswith(PREFIX):
            raise SecretError("unknown secret format")
        try:
            raw = base64.b64decode(token[len(PREFIX):], validate=True)
            plain = self._aead.decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], context.encode("utf-8"))
        except (ValueError, InvalidTag) as exc:
            raise SecretError("cannot decrypt the connector secret") from exc
        data = json.loads(plain.decode("utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
