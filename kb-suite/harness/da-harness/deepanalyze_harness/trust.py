"""Who a turn runs for, told to kb-gateway (contract swarm-trust/v1).

DA-java does not forward a delegation token on its knowledge-tool calls; it
sends its own service key and its session id. So before every turn the
harness:

1. asks Swarm for a delegation token for the user (``audience=kb-gateway``,
   ``actor=agent:<engine>``, ``scope=kb:read``), presenting the principal token
   a plugin host handed it or the ticket an openJiuwen team gave the member;
2. lists the knowledge bases with that token, so "every knowledge base" means
   every one this user may read;
3. binds DA's session id to the user at kb-gateway
   (``PUT /v1/trust/sessions/<id>``); the gateway then answers that session's
   tool calls for this user only.

Without a principal or ticket nothing of this happens (Swarm without trust).
When Swarm or the gateway refuses, the turn fails: running unbound would give
DA the reach of its service key.
"""

from __future__ import annotations

import logging
import os
from urllib.parse import quote, urljoin

import httpx

logger = logging.getLogger(__name__)

DELEGATION_HEADER = "X-Delegation-Token"
ISSUE_PATH = "/trust/v1/token"
SESSIONS_PATH = "/v1/trust/sessions/"


class TrustFailed(Exception):
    """Swarm did not sign, or kb-gateway did not take the binding: the turn must not run unbound."""


def default_trust_url() -> str:
    return f"http://127.0.0.1:{os.getenv('FRONTEND_PORT', '5173')}"


def gateway_base(kb_gateway_url: str, kb_catalog_url: str) -> str:
    """kb-gateway's base URL: configured, or the catalog URL without its ``/v1/kbs``."""
    if kb_gateway_url:
        return kb_gateway_url.rstrip("/")
    catalog = kb_catalog_url.rstrip("/")
    return catalog[: -len("/v1/kbs")] if catalog.endswith("/v1/kbs") else ""


def bound_ids(session_id: str) -> list[str]:
    """DA's session id as the harness builds it and without the tenant part.

    The harness builds ``<tenant>:<prefix><host id>``; which of the two DA puts in X-Session-Id is DA's
    business, so both are bound.
    """
    ids = [session_id]
    if ":" in session_id:
        ids.append(session_id.split(":", 1)[1])
    return [i for i in dict.fromkeys(ids) if i]


class TurnIdentity:
    """Per-turn delegation for one harness (one user: a plugin conversation or a team member)."""

    def __init__(self, *, actor: str, principal: str = "", ticket: str = "", trust_url: str = "",
                 gateway_url: str = "", service_key: str = "",
                 require_delegation: bool = False,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.actor = actor
        self._principal, self._ticket = principal, ticket
        self._trust_url = (trust_url or default_trust_url()).rstrip("/")
        self._gateway_url = gateway_url
        self._service_key = service_key
        self._require_delegation = require_delegation
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return bool(self._principal or self._ticket)

    def adopt_ticket(self, ticket: str) -> None:
        """A ticket the host put in this harness's context env (the main conversation's external harness),
        used when the provider config carried none (a team member gets it in its config env instead)."""
        if ticket and not (self._principal or self._ticket):
            self._ticket = ticket

    def _credential(self) -> dict[str, str]:
        if self._principal:
            return {"X-Swarm-Principal": self._principal}
        return {"X-Swarm-Ticket": self._ticket}

    async def token(self, session_id: str, *, audience: str = "kb-gateway", scope: str = "kb:read") -> str:
        """A delegation token for this turn; "" when Swarm has no token endpoint (trust off)."""
        if not self.enabled:
            if self._require_delegation:
                raise TrustFailed("此任务要求用户身份委托，但宿主未提供用户凭证或会话票据，任务未执行")
            return ""
        body = {"audience": audience, "actor": self.actor, "scope": scope, "session": session_id}
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                resp = await client.post(urljoin(self._trust_url, ISSUE_PATH), json=body,
                                         headers=self._credential())
        except httpx.HTTPError as exc:
            raise TrustFailed(f"无法向 Swarm 申请委托令牌：{type(exc).__name__}") from exc
        if resp.status_code == 404:
            if self._require_delegation:
                raise TrustFailed("此任务要求用户身份委托，但委托服务不可用（HTTP 404），任务未执行")
            logger.info("Swarm has no token endpoint; %s runs without a delegation", self.actor)
            return ""
        if resp.status_code >= 400:
            raise TrustFailed(f"Swarm 没有签发用户委托令牌（HTTP {resp.status_code}），任务未执行")
        try:
            token = resp.json()["token"]
            if not isinstance(token, str) or not token.strip():
                raise ValueError("empty delegation token")
            return token
        except (ValueError, KeyError, TypeError) as exc:
            raise TrustFailed("Swarm 返回的委托令牌格式不对") from exc

    async def bind(self, session_id: str, token: str, *, qualified_only: bool = False) -> None:
        """Tie DA's session to the token's user at kb-gateway."""
        if not token:
            return
        if not self._gateway_url:
            raise TrustFailed("没有知识网关地址，无法把 DA 会话绑定到用户（配置 kb_gateway_url 或 kb_catalog_url）")
        headers = {DELEGATION_HEADER: token}
        if self._service_key:
            headers["Authorization"] = f"Bearer {self._service_key}"
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                for bound in ([session_id] if qualified_only else bound_ids(session_id)):
                    resp = await client.put(f"{self._gateway_url}{SESSIONS_PATH}{quote(bound, safe=':')}",
                                            headers=headers)
                    if resp.status_code >= 400:
                        raise TrustFailed(f"知识网关没有接受用户会话绑定（HTTP {resp.status_code}），任务未执行")
        except httpx.HTTPError as exc:
            raise TrustFailed(f"知识网关不可用，无法绑定会话：{type(exc).__name__}") from exc
