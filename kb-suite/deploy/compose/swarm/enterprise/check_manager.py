"""Run an isolated Manager/Identity smoke test with synthetic users and ephemeral SQLite."""
import http.client
import json
import logging
import os
from pathlib import Path
import secrets
import tempfile
import time
from urllib.parse import urlencode, urlunsplit

from enterprise_cli import executable, run


LOG = logging.Logger("enterprise.check_manager", level=logging.INFO)


def request(port, method, path, body=None, token=None, *, form=False, expected=200) -> dict | None:
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None if body is None else (urlencode(body) if form else json.dumps(body))
    try:
        client.request(method, path, data, headers)
        response = client.getresponse()
        if response.status != expected:
            raise RuntimeError(f"{method} {path} returned HTTP {response.status}")
        return json.loads(response.read()) if expected == 200 else None
    finally:
        client.close()


def check(compose, port, password):
    deadline = time.monotonic() + 60
    while True:
        try:
            request(port, "GET", "/api/health")
            break
        except (RuntimeError, OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    user = "employee_0001"
    path = f"/idp/v1/users/{user}/desktop-key"
    request(port, "GET", path, expected=401)
    login = request(port, "POST", "/idp/v1/auth/token?surface=manager",
                    {"username": "admin", "password": password}, form=True)
    admin = login["access_token"]
    request(port, "POST", "/idp/v1/users/", {"username": user, "user_id": user, "display_name": user,
                                            "password": secrets.token_urlsafe(32)}, admin)
    key = request(port, "POST", path, {"ttl_preset": "1d"}, admin)["key"]
    if not key or request(port, "GET", path, token=admin)["key"] != key:
        raise RuntimeError("The issued desktop key could not be retrieved")

    # Keep synthetic login material out of command lines, files and diagnostic output.
    probe = """
import httpx, sys
result = httpx.post("http://127.0.0.1:8770/v1/auth/desktop-key",
                    headers={"X-Jiuwen-Web-Surface": "user"}, json={"key": sys.stdin.read()})
sys.stdout.write(f"{result.status_code} {result.json().get('user_id') == 'employee_0001'}")
"""
    for expected in (b"200 True", b"401 False"):
        if expected == b"401 False":
            request(port, "DELETE", path, token=admin)
        result = run(*compose, "exec", "-T", "identity", "python", "-B", "-c", probe,
                     data=key.encode(), capture=True, check=False, timeout=20)
        if result.returncode or result.stdout.strip() != expected:
            raise RuntimeError("Unexpected desktop key redemption result")


def services(tag):
    image = "workswarm-enterprise/management:" + tag
    # The isolated Compose network resolves these service names internally.
    manager = urlunsplit(("http", "manager:8765", "", "", ""))
    identity = urlunsplit(("http", "identity:8770", "", "", ""))
    return {
        "identity": {"image": image, "command": ["identity-center"], "tmpfs": ["/tmp"], "environment": {
            "IDENTITY_SQLITE_PATH": "/tmp/identity.db", "IDENTITY_SEED_ADMIN": "true", "IDENTITY_SEED_USER1": "false",
            "IDENTITY_ADMIN_PASSWORD": None, "MANAGER_WEB_PROXY_TARGET": manager,
            "IDENTITY_DESKTOP_SERVER_ORIGIN": "https://service.example.net:5299"}},
        "manager": {"image": image, "command": ["manager-server"], "tmpfs": ["/tmp"], "environment": {
            "MANAGER_SQLITE_PATH": "/tmp/manager.db", "AGENT_RUNTIME_DEPLOY_MODE": "off",
            "MANAGER_WEB_IDP_TARGET": identity, "IDENTITY_PUBLIC_KEY_URL": f"{identity}/v1/auth/public_key"}},
        "manager-web": {"image": "workswarm-enterprise/manager-web:" + tag,
                        "ports": ["127.0.0.1::5273"], "depends_on": ["manager", "identity"], "environment": {
                            "MANAGER_WEB_PORT": "5273", "MANAGER_WEB_PROXY_TARGET": manager,
                            "WORKSPACE_QUOTA_ENABLED": "false"}},
    }


def main():
    docker = str(executable("docker.exe" if os.name == "nt" else "docker"))
    project = "manager-check-" + secrets.token_hex(5)
    password = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp) / "synthetic.json"
        spec.write_text(json.dumps({"services": services(os.getenv("ENTERPRISE_TAG", "local"))}), encoding="utf-8")
        compose = [docker, "compose", "-p", project, "-f", str(spec)]
        os.environ["IDENTITY_ADMIN_PASSWORD"] = password
        try:
            run(*compose, "up", "-d", "--no-build", "--pull", "never")
            address = run(*compose, "port", "manager-web", "5273", capture=True).stdout
            check(compose, int(address.rsplit(b":", 1)[1]), password)
            LOG.info("Manager desktop key issue, redemption and revocation passed.")
        finally:
            run(*compose, "down", "--timeout", "3")


if __name__ == "__main__":
    LOG.addHandler(logging.StreamHandler())
    main()
