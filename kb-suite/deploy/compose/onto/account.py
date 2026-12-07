"""Make sure kb-suite's service account exists in ks-auth, through auth-server's admin API only.

The consumer adapter uses it for the consumer's system settings (the model), and with KBS_TRUST_MODE=off
both adapters act as this one account. Idempotent: an existing account whose password still works is left
alone; one whose password no longer matches onto.env (onto.env was regenerated) gets it reset.

Environment: KSAUTH_URL (http://ks-auth:5056), KSAUTH_ADMIN_TOKEN (auth-server's AUTH_SERVER_ADMIN_TOKEN),
ONTO_ACCOUNT (onto-svc), ONTO_ACCOUNT_PASSWORD, ONTO_ACCOUNT_ROLE (admin). Nothing secret is printed.
Standard library only: it runs in the ks-auth image.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, TextIO

TIMEOUT_S = 10
# deployment-internal addresses: never through a proxy
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Failure(RuntimeError):
    pass


def _call(base: str, method: str, path: str, *, body: Any = None, form: dict | None = None,
          headers: dict | None = None) -> tuple[int, Any]:
    data = None
    sent = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        sent["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        sent["Content-Type"] = "application/json"
    request = urllib.request.Request(urllib.parse.urljoin(base, path), data=data, method=method, headers=sent)
    try:
        with OPENER.open(request, timeout=TIMEOUT_S) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        return status, json.loads(raw.decode("utf-8") or "null")
    except ValueError:
        return status, None


def _users(base: str, admin: dict) -> list[dict]:
    status, payload = _call(base, "GET", "/admin/users", headers=admin)
    if status != 200 or not isinstance(payload, dict):
        raise Failure(f"listing users failed (HTTP {status})")
    return [u for u in payload.get("users") or [] if isinstance(u, dict)]


def _password_works(base: str, username: str, password: str) -> bool:
    status, _ = _call(base, "POST", "/token",
                      form={"grant_type": "password", "username": username, "password": password})
    return status == 200


def ensure(base: str, admin_token: str, username: str, password: str, role: str, email: str = "") -> str:
    admin = {"X-Admin-Token": admin_token}
    existing = next((u for u in _users(base, admin) if u.get("username") == username), None)
    clean_email = email.strip()
    if existing is None:
        body: dict[str, Any] = {"username": username, "password": password, "role": role}
        if clean_email:
            body["email"] = clean_email
        status, payload = _call(base, "POST", "/admin/users", headers=admin, body=body)
        if status not in (200, 201):
            detail = payload.get("error") if isinstance(payload, dict) else ""
            raise Failure(f"creating {username} failed (HTTP {status}) {detail}".strip())
        return "created"
    path = f"/admin/users/{urllib.parse.quote(username, safe='')}"
    updates: dict[str, Any] = {}
    if existing.get("role") != role:
        updates["role"] = role
    if clean_email and existing.get("email") != clean_email.lower():
        updates["email"] = clean_email
    if updates:
        status, payload = _call(base, "PUT", path, headers=admin, body=updates)
        if status != 200:
            detail = payload.get("error") if isinstance(payload, dict) else ""
            raise Failure(f"updating {username} failed (HTTP {status}) {detail}".strip())
    if _password_works(base, username, password):
        return "updated" if updates else "exists"
    status, _ = _call(base, "PUT", path, headers=admin, body={"password": password})
    if status != 200:
        raise Failure(f"resetting the password of {username} failed (HTTP {status})")
    return "password reset"


def _emit(stream: TextIO, message: str) -> None:
    """Write one line through logging, unformatted, to the given stream."""
    logger = logging.getLogger("onto.account")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("%s", message)
    finally:
        logger.removeHandler(handler)
        handler.close()


def main() -> int:
    base = os.environ.get("KSAUTH_URL", "http://ks-auth:5056")  # NOSONAR(S5332) deployment-internal address
    admin_token = os.environ.get("KSAUTH_ADMIN_TOKEN", "")
    username = os.environ.get("ONTO_ACCOUNT", "onto-svc")
    password = os.environ.get("ONTO_ACCOUNT_PASSWORD", "")
    role = os.environ.get("ONTO_ACCOUNT_ROLE", "admin")
    email = os.environ.get("ONTO_ACCOUNT_EMAIL", "")
    if not (admin_token and password):
        _emit(sys.stderr, "KSAUTH_ADMIN_TOKEN and ONTO_ACCOUNT_PASSWORD are required")
        return 2
    try:
        outcome = ensure(base, admin_token, username, password, role, email=email)
    except (Failure, OSError) as exc:
        _emit(sys.stderr, f"ks-auth account {username}: {exc}")
        return 1
    _emit(sys.stdout, f"ks-auth account {username}: {outcome}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
