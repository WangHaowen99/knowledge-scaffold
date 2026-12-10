"""Who may log in: the platform's auth-server (``ks-auth`` in kb-suite), not a file of our own.

A login is auth-server's OAuth2 password grant (``POST /token``); the role comes from ``/userinfo``, which
reads auth-server's store rather than the token. The subject of the identity assertion is the auth-server
user name, so Swarm's delegation tokens name the same user the permission service (authz) knows.

auth-server has no tenants or groups: every user gets the deployment's ``tenant`` and no groups (groups
that grant access come from the knowledge backend, through authz). An auth-server ``admin`` gets
``admin_roles`` (``kb-admin`` and ``swarm-admin`` by default).

The refresh token of the login is kept in the session cookie; ``refresh`` trades it in again so a deleted
user or a changed password (auth-server bumps the token version) ends the Swarm session too.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class User:
    id: str
    name: str
    tenant: str
    groups: tuple[str, ...]
    roles: tuple[str, ...]


@dataclass(frozen=True)
class Capabilities:
    registration_enabled: bool = False
    needs_setup: bool = False


class LoginRefused(Exception):
    """auth-server said no; the message is shown on the login page."""


class ActionRefused(Exception):
    """auth-server rejected an account action (register, setup, password change)."""

    def __init__(self, message: str, *, status_code: int = 400, violations: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.violations = violations


class Unavailable(Exception):
    """auth-server could not be asked (down, timed out, or answered something unexpected)."""


class AuthServer:
    def __init__(self, url: str, *, tenant: str, admin_roles: tuple[str, ...], admin_token: str = "",
                 timeout_s: float = 5.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.tenant, self.admin_roles = tenant, admin_roles
        self._admin_token = admin_token
        # deployment-internal address: never through a proxy
        self._client = httpx.AsyncClient(base_url=url.rstrip("/"), timeout=timeout_s, transport=transport,
                                         trust_env=False)

    async def close(self) -> None:
        await self._client.aclose()

    async def login(self, username: str, password: str) -> tuple[User, str]:
        """The user and the refresh token; ``LoginRefused`` for a wrong password or a password to change."""
        tokens = await self._token({"grant_type": "password", "username": username, "password": password})
        if tokens is None:
            raise LoginRefused("用户名或密码不对")
        found = await self._userinfo(tokens["access_token"])
        if found is None:
            raise LoginRefused("用户名或密码不对")
        user, must_change = found
        if must_change:
            raise LoginRefused("请先到平台登录页修改初始密码，再登录这里")
        return user, tokens["refresh_token"]

    async def refresh(self, refresh_token: str) -> User | None:
        """The user the refresh token still stands for, or None when auth-server no longer accepts it."""
        tokens = await self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})
        if tokens is None:
            return None
        found = await self._userinfo(tokens["access_token"])
        return None if found is None or found[1] else found[0]

    async def capabilities(self) -> Capabilities:
        try:
            response = await self._client.get("/capabilities")
        except httpx.HTTPError as exc:
            raise Unavailable(type(exc).__name__) from None
        data = self._json(response)
        return Capabilities(
            registration_enabled=bool(data.get("registration_enabled", False)),
            needs_setup=bool(data.get("needs_setup", False)),
        )

    async def setup_admin(self, username: str, password: str, email: str = "") -> None:
        payload: dict[str, str] = {"username": username, "password": password}
        if email.strip():
            payload["email"] = email.strip()
        try:
            response = await self._client.post("/setup", json=payload)
        except httpx.HTTPError as exc:
            raise Unavailable(type(exc).__name__) from None
        if response.status_code in (200, 201):
            return
        self._raise_action_error(response)

    async def register(self, username: str, password: str, email: str = "", client_ip: str = "") -> None:
        payload: dict[str, str] = {"username": username, "password": password}
        if email.strip():
            payload["email"] = email.strip()
        headers = {"X-Forwarded-For": client_ip} if client_ip else {}
        try:
            response = await self._client.post("/register", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise Unavailable(type(exc).__name__) from None
        if response.status_code in (200, 201):
            return
        self._raise_action_error(response)

    async def change_password(self, username: str, old_password: str, new_password: str) -> None:
        if not self._admin_token:
            raise Unavailable("admin token not configured")
        try:
            response = await self._client.put(
                "/admin/change-password",
                json={"username": username, "old_password": old_password, "new_password": new_password},
                headers={"X-Admin-Token": self._admin_token},
            )
        except httpx.HTTPError as exc:
            raise Unavailable(type(exc).__name__) from None
        if response.status_code == 200:
            return
        self._raise_action_error(response)

    @staticmethod
    def _raise_action_error(response: httpx.Response) -> None:
        if response.status_code >= 500 and response.status_code != 503:
            raise Unavailable(f"HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            if response.status_code == 503:
                raise Unavailable("HTTP 503") from None
            raise Unavailable(f"HTTP {response.status_code}") from None
        if not isinstance(data, dict):
            raise Unavailable(f"HTTP {response.status_code}")
        message = str(data.get("error") or f"操作失败（HTTP {response.status_code}）")
        raw_violations = data.get("violations")
        violations = tuple(str(v) for v in raw_violations) if isinstance(raw_violations, list) else ()
        if response.status_code == 503 and "未开启" not in message:
            raise Unavailable(message)
        raise ActionRefused(message, status_code=response.status_code, violations=violations)

    async def _token(self, form: dict[str, str]) -> dict[str, str] | None:
        try:
            response = await self._client.post("/token", data=form)
        except httpx.HTTPError as exc:
            raise Unavailable(type(exc).__name__) from None
        if response.status_code in (400, 401):
            return None
        tokens = self._json(response)
        access, refresh = tokens.get("access_token"), tokens.get("refresh_token")
        if not isinstance(access, str) or not isinstance(refresh, str):
            raise Unavailable("token response without tokens")
        return {"access_token": access, "refresh_token": refresh}

    async def _userinfo(self, access_token: str) -> tuple[User, bool] | None:
        """The user and whether they still have to change their password; None if the user is gone."""
        try:
            response = await self._client.get("/userinfo", headers={"Authorization": f"Bearer {access_token}"})
        except httpx.HTTPError as exc:
            raise Unavailable(type(exc).__name__) from None
        if response.status_code == 401:
            return None
        info = self._json(response)
        subject = info.get("sub")
        if not isinstance(subject, str) or not subject:
            raise Unavailable("userinfo without a subject")
        roles = self.admin_roles if info.get("role") == "admin" else ()
        user = User(id=subject, name=subject, tenant=self.tenant, groups=(), roles=roles)
        return user, bool(info.get("password_change_required"))

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        if response.status_code != 200:
            raise Unavailable(f"HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            raise Unavailable("not JSON") from None
        if not isinstance(data, dict):
            raise Unavailable("not an object")
        return data
