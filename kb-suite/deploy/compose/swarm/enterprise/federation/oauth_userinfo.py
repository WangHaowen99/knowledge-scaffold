"""Confidential OAuth 2.0 code client for providers with a trusted profile API."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import ssl
import time
from typing import Annotated, Literal, Mapping
from urllib.parse import urlencode, urlsplit

import httpx
from openjiuwen_runtime.service import (
    ExternalIdentity, FederationAuthenticationResult, FederationConnection,
    FederationError, FederationProvider, SystemContext,
)
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator
from sqlalchemy import select, update

from identity_center.infrastructure.utils import validate_identity_id
from identity_center.models.identity_models import FEDERATION_LOGIN_STATE_TABLE_DEF, NO_ORG_GROUP_ID
from .contracts import FederationTokenResult
from .oidc.verifier import _safe_url


def _validate_workbench_callback(value: str, connection_id: str) -> None:
    """The browser callback may use HTTP independently of the provider's transport."""
    callback = urlsplit(value)
    _ = callback.port  # Reject invalid or out-of-range ports.
    if callback.scheme not in ("http", "https") or not callback.hostname:
        raise ValueError("Expected an HTTP or HTTPS workbench URL")
    if callback.username is not None or callback.password is not None:
        raise ValueError("Unexpected user information in callback URL")
    if any(char.isspace() or char in "\\?#" for char in value):
        raise ValueError("Unexpected characters in callback URL")
    if not callback.path.endswith(f"/v1/auth/federation/{connection_id}/callback"):
        raise ValueError("Unexpected Identity callback path")


class UserInfoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, str_strip_whitespace=True)

    provider_type: Literal["oauth2_userinfo"]
    connection_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=128)
    issuer: str = Field(min_length=1, max_length=512)
    organization_id: str = Field(min_length=1, max_length=64)
    client_id: str = Field(min_length=1)
    client_secret: SecretStr = Field(min_length=1)
    redirect_uri: str
    authorization_endpoint: str
    logout_endpoint: str | None = None
    token_endpoint: str
    userinfo_endpoint: str
    scope: str = Field(min_length=1)
    display: str | None = None
    subject_field: str = Field(min_length=1)
    subject_prefix: Annotated[str, StringConstraints(strip_whitespace=False, pattern=r"^\S+$")] | None = None
    user_id_strategy: Literal["generated", "external_subject"] = "generated"
    name_fields: list[str] = Field(default_factory=lambda: ["name"])
    tenant_field: str | None = None
    expected_tenant: str | None = None
    userinfo_auth: Literal["bearer", "query"] = "bearer"
    pkce: bool = True
    ca_bundle: str | None = None
    surface: Literal["user"] = "user"
    flow: Literal["server_code"] = "server_code"
    handoff_access_token: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_connection(self):
        self.issuer = self.issuer.rstrip("/")
        origin = urlsplit(_safe_url(self.issuer, allow_http=True))
        endpoints = [self.authorization_endpoint, self.token_endpoint, self.userinfo_endpoint]
        if self.logout_endpoint is not None:
            endpoints.append(self.logout_endpoint)
        for value in endpoints:
            endpoint = urlsplit(_safe_url(value, allow_http=True))
            if (endpoint.scheme, endpoint.netloc) != (origin.scheme, origin.netloc):
                raise ValueError("UserInfo endpoints must share the issuer origin")
        _validate_workbench_callback(self.redirect_uri, self.connection_id)
        if (self.tenant_field, self.expected_tenant) != (None, None) and not (
            self.tenant_field and self.expected_tenant
        ):
            raise ValueError("Configure both tenant_field and expected_tenant")
        validate_identity_id(self.organization_id, field="organization_id")
        if self.organization_id == NO_ORG_GROUP_ID or not self.client_secret.get_secret_value().strip():
            raise ValueError("A real organization and client credential are required")
        return self

    def logout_url(self) -> str | None:
        """Send the browser back to a fixed workbench origin after enterprise sign-out."""
        if not self.logout_endpoint:
            return None
        web = urlsplit(self.redirect_uri)
        target = f"{web.scheme}://{web.netloc}/"
        return self.logout_endpoint + "?" + urlencode({"redirect": target})


class UserInfoCallback(dict):
    """Created only after the login service binds and consumes the browser request."""

    def __init__(self, parameters, data):
        super().__init__(parameters)
        self.verifier = data.get("oauth_verifier")


def _claim(profile: dict, field: str, *, exact: bool = False) -> str:
    value = profile
    for key in field.split("."):
        if not isinstance(value, dict):
            return ""
        value = value.get(key)
    if exact:
        return value if isinstance(value, str) and value == value.strip() else ""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def _subject(profile: dict, cfg: UserInfoConfig) -> str:
    """Apply the connection's literal prefix once, before platform ID validation."""
    direct = cfg.user_id_strategy == "external_subject"
    prefix = cfg.subject_prefix
    subject = _claim(profile, cfg.subject_field, exact=direct or prefix is not None)
    if prefix is not None:
        if not subject.startswith(prefix):
            raise FederationError("External user identifier does not match the configured prefix")
        subject = subject.removeprefix(prefix)
    invalid_text = not subject.isprintable() or subject != subject.strip()
    if not subject or len(subject) > 256 or invalid_text:
        raise FederationError("Invalid external user identifier")
    if direct:
        try:
            validate_identity_id(subject, field="user_id")
        except ValueError:
            raise FederationError("External identifier is not a valid platform user ID") from None
    return subject


def _handoff_expiry(bundle: dict) -> int | None:
    """Use the provider's OAuth lifetime, including for opaque bearer tokens."""
    if "expires_in" not in bundle:
        return None
    seconds = bundle["expires_in"]
    if isinstance(seconds, str):
        if len(seconds) <= 16 and seconds.isascii() and seconds.isdecimal():
            seconds = int(seconds)
    now = int(time.time())
    if type(seconds) is not int:
        # Do not accept JSON booleans or other non-numeric lifetimes.
        raise FederationError("Invalid OAuth access token lifetime")
    # Some identity providers report expires_in as an absolute epoch-millisecond
    # expiry (issue time plus the lifetime) instead of seconds from now. A real
    # seconds-based lifetime never reaches this magnitude before the year 9999.
    if seconds > 10**12:
        expires_at = seconds // 1000
        # Unix seconds through the end of year 9999.
        if not now < expires_at <= 253402300799:
            raise FederationError("Invalid OAuth access token lifetime")
        return expires_at
    # Unix seconds through the end of year 9999.
    if not 0 < seconds <= 253402300799 - now:
        raise FederationError("Invalid OAuth access token lifetime")
    return now + seconds


class UserInfoProvider(FederationProvider):
    def __init__(self, handler, options: UserInfoConfig):
        self.options = options
        self._context = SystemContext(db=handler)
        self._states = handler.get_table(FEDERATION_LOGIN_STATE_TABLE_DEF.table_name)
        self._tls = ssl.create_default_context(cafile=options.ca_bundle)

    async def begin_login(self, connection: FederationConnection, authorization_request_id: str) -> str:
        cfg = self.options
        params = dict(client_id=cfg.client_id, response_type="code", scope=cfg.scope,
                      redirect_uri=cfg.redirect_uri, state=authorization_request_id)
        if cfg.display:
            params["display"] = cfg.display
        if cfg.pkce:
            verifier = secrets.token_urlsafe(48)
            table = self._states
            where = (table.c.request_id == authorization_request_id,
                     table.c.connection_id == connection.connection_id)
            async with self._context.transaction() as db:
                row = (await db.execute(select(table).where(*where))).mappings().one_or_none()
                if row is None:
                    raise FederationError("Missing OAuth login request")
                data = dict(row["data"] or {}, oauth_verifier=verifier)
                await db.execute(update(table).where(*where).values(data=data))
            digest = hashlib.sha256(verifier.encode("ascii")).digest()
            params.update(code_challenge_method="S256",
                          code_challenge=base64.urlsafe_b64encode(digest).decode().rstrip("="))
        return cfg.authorization_endpoint + "?" + urlencode(params)

    async def _json(self, method: str, url: str, **kwargs) -> dict:
        # A few legacy profile APIs require a query token. Use the transport directly
        # to avoid client request-line logging, redirects and persisted cookies.
        try:
            request = httpx.Request(method, url, **kwargs,
                                    extensions={"timeout": httpx.Timeout(10.0).as_dict()})
            async with httpx.AsyncHTTPTransport(verify=self._tls, trust_env=False) as transport:
                response = await transport.handle_async_request(request)
                try:
                    if not response.is_success:
                        raise FederationError("OAuth provider declined the request")
                    body = bytearray()
                    async for block in response.aiter_bytes():
                        body.extend(block)
                        if len(body) > 262144:
                            raise FederationError("OAuth response is too large")
                finally:
                    await response.aclose()
            data = json.loads(body)
            if not isinstance(data, dict) or "error" in data:
                raise FederationError("Invalid OAuth provider response")
            return data
        except (httpx.HTTPError, ValueError, TypeError, RecursionError):
            raise FederationError("OAuth provider unavailable or invalid response") from None

    async def consume_callback(
        self, connection: FederationConnection, parameters: Mapping[str, str]
    ) -> FederationAuthenticationResult:
        cfg = self.options
        if not isinstance(parameters, UserInfoCallback) or parameters.get("error"):
            raise FederationError("OAuth authorization did not complete")
        if not parameters.get("code") or parameters.get("iss", cfg.issuer) != cfg.issuer:
            raise FederationError("OAuth authorization did not complete")
        form = dict(grant_type="authorization_code", code=parameters["code"],
                    client_id=cfg.client_id, client_secret=cfg.client_secret.get_secret_value(),
                    redirect_uri=cfg.redirect_uri)
        if cfg.pkce:
            if not parameters.verifier:
                raise FederationError("Missing OAuth login context")
            form["code_verifier"] = parameters.verifier
        bundle = await self._json("POST", cfg.token_endpoint, data=form)
        token = bundle.get("access_token")
        token_type = bundle.get("token_type", "Bearer")
        if not isinstance(token_type, str) or token_type.lower() != "bearer":
            raise FederationError("Invalid OAuth token response")
        if not isinstance(token, str) or not token:
            raise FederationError("Invalid OAuth token response")
        if not token.isascii() or not token.isprintable() or " " in token:
            raise FederationError("Invalid OAuth token response")
        expires_at = None
        if cfg.handoff_access_token:
            # The official runtime serializes request extensions into a 4 KiB envelope.
            if len(json.dumps({"X-User-Token": f"Bearer {token}"}, separators=(",", ":"))) > 4096:
                raise FederationError("OAuth access token exceeds the runtime header limit")
            expires_at = _handoff_expiry(bundle)
        if cfg.userinfo_auth == "query":
            query = dict(access_token=token, scope=cfg.scope, client_id=cfg.client_id)
            profile = await self._json("GET", cfg.userinfo_endpoint, params=query)
        else:
            profile = await self._json("GET", cfg.userinfo_endpoint,
                                       headers={"Authorization": f"Bearer {token}"})
        if cfg.tenant_field and _claim(profile, cfg.tenant_field) != cfg.expected_tenant:
            raise FederationError("User not assigned to this organization")
        subject = _subject(profile, cfg)
        names = (_claim(profile, field) for field in cfg.name_fields)
        display_name = next((name for name in names if name and name.isprintable()), subject)
        identity = ExternalIdentity(
            connection_id=connection.connection_id, issuer=connection.issuer,
            external_subject=subject, display_name=display_name[:128],
        )
        if cfg.handoff_access_token:
            if expires_at is not None and expires_at <= time.time():
                raise FederationError("OAuth access token expired during login")
            # Identity Center binds the handoff to the resolved platform user and login code.
            # Never pass upstream refresh tokens or other provider-specific fields.
            return FederationTokenResult(
                authorization_request_id=parameters["state"], identity=identity,
                token_bundle={"access_token": token}, access_expires_at=expires_at,
            )
        return FederationAuthenticationResult(authorization_request_id=parameters["state"], identity=identity)
