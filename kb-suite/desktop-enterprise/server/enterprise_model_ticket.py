"""Short-lived DA model credentials scoped to a single enterprise Agent."""

import base64
import hashlib
import hmac
import json
import os
import time


def _sign(payload: str) -> str:
    shared_secret = os.environ.get("DA_ENGINE_SECRET", "")
    if not shared_secret:
        raise ValueError("Enterprise DA model proxy requires a shared secret")
    key = hmac.digest(shared_secret.encode(), b"workswarm:enterprise-da-model:v1", hashlib.sha256)
    return hmac.new(key, payload.encode("ascii"), hashlib.sha256).hexdigest()


def issue(group_id: str, bot_id: str, user_id: str) -> str:
    if not all((group_id, bot_id, user_id)):
        raise ValueError("Enterprise DA model proxy requires a tenant context")
    claims = {"group_id": group_id, "bot_id": bot_id, "user_id": user_id, "exp": int(time.time()) + 1800}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{payload}.{_sign(payload)}"


def verify(authorization: str) -> dict:
    scheme, _, ticket = authorization.partition(" ")
    if scheme.lower() != "bearer" or len(ticket) > 4096:
        raise ValueError("Invalid enterprise DA model ticket")
    payload, _, signature = ticket.partition(".")
    if not payload or not signature:
        raise ValueError("Invalid enterprise DA model ticket")
    if not hmac.compare_digest(signature, _sign(payload)):
        raise ValueError("Invalid enterprise DA model ticket")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if claims["exp"] <= time.time():
        raise ValueError("Expired enterprise DA model ticket")
    return {key: claims[key] for key in ("group_id", "bot_id", "user_id")}
