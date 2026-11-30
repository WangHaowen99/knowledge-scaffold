"""Delegation tokens for the calls a plugin makes for the signed-in user (contract swarm-trust/v1).

With its trust mode on, Swarm's entry adds ``X-Swarm-Principal`` (a principal
token) to every connection it forwards. A plugin hands that to Swarm's token
endpoint, which only answers inside the Swarm container, and gets a delegation
token for kb-gateway that names the user and this plugin. The plugin sends it as
``X-Delegation-Token`` next to its service key, so the gateway answers for that
user only.

Without a principal (trust off, a Swarm without the trust patch) nothing
changes: no token, the service key alone, as before. A Swarm that refuses to
sign (the plugin was disabled by an administrator, the principal is not valid)
raises ``TrustRefused``; the plugin must not fall back to its service key then.

The plugin directories are deployed separately, so this file is copied into
each of them; ``swarm-kb-plugin/tests/test_swarm_trust.py`` checks the copies
are identical.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import time
from urllib.parse import urljoin
from collections import OrderedDict
from typing import Any

import httpx

logger = logging.getLogger(__name__)

PRINCIPAL_HEADER = "X-Swarm-Principal"
DELEGATION_HEADER = "X-Delegation-Token"
ISSUE_PATH = "/trust/v1/token"
# a cached token is replaced this long before it expires
REFRESH_EARLY_S = 60.0
CACHE_LIMIT = 256
# after "no token endpoint here" (trust off, unpatched Swarm) the endpoint is asked again this much later
UNAVAILABLE_RETRY_S = 60.0
_DIR_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class TrustRefused(Exception):
    """Swarm has a token endpoint and said no."""


def principal_of(connection: Any) -> str:
    """The principal token on a connection's handshake headers, "" when there is none.

    ``connection`` is whatever the host hands a handler: a Starlette WebSocket
    (``headers``), a ``websockets`` connection (``request_headers``) or the
    host's wrapper that passes attribute access through to one of them.
    """
    for attr in ("headers", "request_headers"):
        try:
            headers = getattr(connection, attr, None)
        except Exception:  # noqa: BLE001 - a wrapper without that attribute
            headers = None
        if headers is None:
            continue
        try:
            value = headers.get(PRINCIPAL_HEADER) or headers.get(PRINCIPAL_HEADER.lower())
        except Exception:  # noqa: BLE001 - not a mapping
            value = None
        if value:
            return str(value).strip()
    return ""


def claims_of(token: str) -> dict[str, Any]:
    """The claims of a token Swarm just returned to this process. Not a verification: never use it on input."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return {}
    try:
        data = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def dir_name(user_id: str) -> str:
    """A directory name for a user id: the id itself when it is a plain name, otherwise a hash of it."""
    if _DIR_NAME.match(user_id or "") and user_id not in (".", ".."):
        return user_id
    return "u-" + hashlib.sha256((user_id or "").encode("utf-8")).hexdigest()[:24]


def trust_url() -> str:
    """Swarm's web port inside its container, where the token endpoint is."""
    explicit = os.getenv("SWARM_TRUST_URL", "").strip()
    return (explicit or f"http://127.0.0.1:{os.getenv('FRONTEND_PORT', '5173')}").rstrip("/")


class DelegationSource:
    """Delegation tokens for one actor, cached per principal until shortly before they expire."""

    def __init__(self, actor: str, scope: str, audience: str = "kb-gateway", *,
                 transport: httpx.AsyncBaseTransport | None = None, clock: Any = time.time) -> None:
        self.actor, self.scope, self.audience = actor, scope, audience
        self._transport = transport  # test seam
        self._clock = clock
        self._cache: OrderedDict[tuple[str, str], tuple[str, float]] = OrderedDict()
        self._unavailable_until = 0.0

    async def token(self, principal: str, *, session: str = "") -> str:
        """A delegation token for the principal's user, or "" when Swarm signs none here (trust off)."""
        if not principal:
            return ""
        now = self._clock()
        if now < self._unavailable_until:
            return ""
        key = (principal, session)
        cached = self._cache.get(key)
        if cached is not None and cached[1] - REFRESH_EARLY_S > now:
            self._cache.move_to_end(key)
            return cached[0]
        body = {"audience": self.audience, "actor": self.actor, "scope": self.scope}
        if session:
            body["session"] = session
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                resp = await client.post(urljoin(trust_url(), ISSUE_PATH), json=body,
                                         headers={PRINCIPAL_HEADER: principal})
        except httpx.HTTPError as exc:
            logger.info("no Swarm token endpoint (%s): calls go out with the service key only", type(exc).__name__)
            self._unavailable_until = now + UNAVAILABLE_RETRY_S
            return ""
        if resp.status_code == 404:
            self._unavailable_until = now + UNAVAILABLE_RETRY_S
            return ""
        if resp.status_code >= 400:
            raise TrustRefused(_reason(resp))
        try:
            data = resp.json()
            token = str(data["token"])
            expires_at = float(data.get("expires_at") or claims_of(token).get("exp") or now)
        except (ValueError, KeyError, TypeError) as exc:
            raise TrustRefused("Swarm 返回的委托令牌格式不对") from exc
        self._cache[key] = (token, expires_at)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_LIMIT:
            self._cache.popitem(last=False)
        return token


def _reason(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    error = data.get("error") if isinstance(data, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    return f"Swarm 没有签发委托令牌：{message or resp.text[:200] or resp.status_code}"
