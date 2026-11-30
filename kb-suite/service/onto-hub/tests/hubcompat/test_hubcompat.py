"""The Hub-compatible read API, checked the way the evaluation service reads a Hub.

The evaluation service (``eval-service/evaluation/packages.py``) fetches a receipt, then the zip; it checks the
zip's SHA-256 against the receipt, that the zip has one top folder equal to the manifest ``id`` and to
``ontology_id``, and that the manifest version equals the receipt's. Keys, tokens, users and addresses are
synthetic and made at run time.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import secrets
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import yaml
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from onto_hub.app import create_app
from onto_hub.config import Settings
from onto_hub.deps import build_access
from onto_hub.hubcompat.auth import AuthServerVerifier, kb_suite_user
from onto_hub.hubcompat.package import release_id, version_of

FIXTURE = Path(__file__).resolve().parents[1] / "registry" / "fixtures" / "change-lifecycle"
ISSUER, AUDIENCE, JWKS_URL = "https://auth.example.com", "knowledge-scaffold", "https://auth.example.com/jwks.json"
TENANT = "tenant-a"
API = "/hub-compat/api"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _uint(value: int) -> str:
    return _b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


class AuthServer:
    """Signs auth-server style access tokens with a throwaway RSA key."""

    def __init__(self, kid: str = "k1") -> None:
        self.kid = kid
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwks_reads = 0

    def jwks(self) -> dict:
        numbers = self.key.public_key().public_numbers()
        return {"keys": [{"kty": "RSA", "kid": self.kid, "alg": "RS256", "use": "sig", "n": _uint(numbers.n),
                          "e": _uint(numbers.e)}]}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.jwks_reads += 1
        return httpx.Response(200, json=self.jwks())

    def token(self, user: str, **changes) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": user, "role": "user", "typ": "access", "iat": now,
                  "exp": now + 900, **changes}
        header = {"alg": "RS256", "typ": "JWT", "kid": self.kid}
        signing = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
        signature = self.key.sign(signing.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        return f"{signing}.{_b64(signature)}"


def zip_fixture(root: str = "", manifest_id: str | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path in sorted(p for p in FIXTURE.rglob("*") if p.is_file()):
            name = path.relative_to(FIXTURE).as_posix()
            data = path.read_bytes()
            if name == "manifest.yaml" and manifest_id:
                data = data.replace(b"id: synthetic-change-lifecycle", f"id: {manifest_id}".encode())
            archive.writestr(f"{root}/{name}" if root else name, data)
    return out.getvalue()


def members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


class Env:
    def __init__(self, tmp_path: Path, *, service_token: str | None = None) -> None:
        self.auth = AuthServer()
        self.service_token = secrets.token_urlsafe(24) if service_token is None else service_token
        self.plugin_key = secrets.token_hex(12)
        settings = Settings(keys="plugin=T_PLUGIN:read,write,manage", trust_mode="off", tenant=TENANT,
                            state_dir=str(tmp_path / "state"), hubcompat_service_token=self.service_token,
                            ks_auth_jwks_url=JWKS_URL, ks_auth_issuer=ISSUER, ks_auth_audience=AUDIENCE)
        access = build_access(settings, env={"T_PLUGIN": self.plugin_key})
        self.app = create_app(settings, access=access)
        self.app.state.hubcompat.verifier = AuthServerVerifier(JWKS_URL, ISSUER, AUDIENCE,
                                                               transport=httpx.MockTransport(self.auth.handle))
        self.client = TestClient(self.app)

    def onto(self, user: str = "alice") -> dict[str, str]:
        return {"Authorization": f"Bearer {self.plugin_key}", "X-User-Id": user}

    def hub(self, user: str | None = "alice", **changes) -> dict[str, str]:
        headers = {"X-Hub-Service-Token": self.service_token}
        if user is not None:
            headers["Authorization"] = f"Bearer {self.auth.token(user, **changes)}"
        return headers

    def package(self, owner: str = "alice") -> str:
        created = self.client.post("/v1/packages", headers=self.onto(owner), json={"name": "合成工程变更本体"})
        assert created.status_code == 201, created.text
        return created.json()["id"]

    def upload(self, package_id: str, data: bytes, owner: str = "alice") -> dict:
        meta = {"kind": "release", "origin": {"kind": "modeling"}}
        response = self.client.post(f"/v1/packages/{package_id}/versions", headers=self.onto(owner),
                                    data={"meta": json.dumps(meta)}, files={"file": ("p.zip", data, "application/zip")})
        assert response.status_code == 201, response.text
        return response.json()


@pytest.fixture
def env(tmp_path):
    value = Env(tmp_path)
    with value.client:
        yield value


def test_release_ids_are_version_numbers_the_evaluation_service_accepts():
    assert release_id("1.3.0") == "1-3-0" and version_of("1-3-0") == "1.3.0"
    for bad in ("1.3.0", "1-3", "01-3-0", "a-b-c", ""):
        assert version_of(bad) is None


def test_federated_names_map_back_to_kb_suite_users_of_the_tenant():
    assert kb_suite_user("kbs.tenant-a.alice", prefix="kbs.", tenant="tenant-a") == "alice"
    assert kb_suite_user("kbs.tenant.a.alice", prefix="kbs.", tenant="tenant.a") == "alice"
    assert kb_suite_user("kbs.tenant-b.alice", prefix="kbs.", tenant="tenant-a") is None
    assert kb_suite_user("kbs." + "f" * 24, prefix="kbs.", tenant="tenant-a") is None
    assert kb_suite_user("alice", prefix="kbs.", tenant="tenant-a") is None
    assert kb_suite_user("kbs.tenant-a.", prefix="kbs.", tenant="tenant-a") is None


def test_a_version_is_served_as_a_hub_release_the_evaluation_service_can_check(env):
    package_id = env.package()
    first = env.upload(package_id, zip_fixture(root="synthetic-change-lifecycle"))
    second = env.upload(package_id, zip_fixture())
    alice = env.hub(f"kbs.{TENANT}.alice")
    listed = env.client.get(f"{API}/packages", headers=alice)
    assert listed.status_code == 200, listed.text
    page = listed.json()
    assert page["total"] == 1 and page["next_offset"] is None
    assert page["items"][0]["ontology_id"] == package_id and page["items"][0]["latest_release_version"] == "1.1.0"
    releases = env.client.get(f"{API}/packages/{package_id}/releases", headers=alice).json()
    assert [r["release_id"] for r in releases["items"]] == ["1-1-0", "1-0-0"]
    assert env.client.get(f"{API}/packages/{package_id}/releases?limit=1", headers=alice).json()["next_offset"] == 1
    receipt = env.client.get(f"{API}/packages/{package_id}/releases/1-0-0", headers=alice).json()
    assert {k: receipt[k] for k in ("ontology_id", "release_id", "version", "kind", "status")} == {
        "ontology_id": package_id, "release_id": "1-0-0", "version": "1.0.0", "kind": "release",
        "status": "committed"}
    download = env.client.get(f"{API}/packages/{package_id}/releases/1-0-0/package", headers=alice)
    assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
    raw = download.content
    digest = hashlib.sha256(raw).hexdigest()
    assert digest == receipt["package_digest"] == download.headers["x-package-digest"] and receipt["size"] == len(raw)
    served = members(raw)
    assert {name.split("/", 1)[0] for name in served} == {package_id}
    manifest = yaml.safe_load(served[f"{package_id}/manifest.yaml"])
    assert manifest["id"] == package_id and manifest["version"] == receipt["version"]
    assert manifest["kind"] == "ontology-package" and str(manifest["schema_version"]) in ("0.1", "0.2")
    # everything but the manifest is the version's own file, generated mappings included
    stored = members(env.client.get(f"/v1/packages/{package_id}/versions/1.0.0/package.zip",
                                    headers=env.onto()).content)
    own = {name.split("/", 1)[1]: data for name, data in stored.items() if not name.endswith("manifest.yaml")}
    assert own == {name.split("/", 1)[1]: data for name, data in served.items() if not name.endswith("manifest.yaml")}
    # the same bytes every time, so the receipt's digest holds; the summary is the newest version
    again = env.client.get(f"{API}/packages/{package_id}/releases/1-0-0/package", headers=alice).content
    assert again == raw and first["digest"] != second["digest"]
    summary = env.client.get(f"{API}/packages/{package_id}", headers=alice).json()
    assert summary["version"] == "1.1.0"


def test_a_zip_already_named_after_the_package_is_served_unchanged(env):
    package_id = env.package()
    version = env.upload(package_id, zip_fixture(root=package_id, manifest_id=package_id))
    receipt = env.client.get(f"{API}/packages/{package_id}/releases/1-0-0",
                             headers=env.hub(f"kbs.{TENANT}.alice")).json()
    assert "sha256:" + receipt["package_digest"] == version["digest"]


def test_the_evaluation_part_asks_for_the_same_release(env):
    package_id = env.package()
    env.upload(package_id, zip_fixture())
    ref = env.client.portal.call(env.app.state.hubcompat.releases.package_ref, package_id, "1.0.0")
    receipt = env.client.get(f"{API}/packages/{package_id}/releases/1-0-0",
                             headers=env.hub(f"kbs.{TENANT}.alice")).json()
    assert ref == {k: receipt[k] for k in ("ontology_id", "release_id", "package_digest")}


def test_only_members_of_the_package_read_it(env):
    package_id = env.package()
    env.upload(package_id, zip_fixture())
    env.client.put(f"/v1/packages/{package_id}/access", headers=env.onto(),
                   json={"members": [{"type": "user", "id": "bob", "role": "asker"}]})
    url = f"{API}/packages/{package_id}/releases/1-0-0"
    assert env.client.get(url, headers=env.hub(f"kbs.{TENANT}.bob")).status_code == 200
    for name in (f"kbs.{TENANT}.carol", "kbs.tenant-b.alice", "kbs." + "e" * 24, "alice"):
        assert env.client.get(url, headers=env.hub(name)).status_code == 404, name
    assert env.client.get(f"{API}/packages", headers=env.hub(f"kbs.{TENANT}.carol")).json()["total"] == 0


def test_the_service_token_and_a_valid_auth_server_token_are_both_required(env):
    package_id = env.package()
    env.upload(package_id, zip_fixture())
    url = f"{API}/packages/{package_id}/releases"
    alice = f"kbs.{TENANT}.alice"
    assert env.client.get(url, headers=env.hub(alice)).status_code == 200
    no_service = {"Authorization": env.hub(alice)["Authorization"]}
    assert env.client.get(url, headers=no_service).status_code == 401
    wrong_service = {**env.hub(alice), "X-Hub-Service-Token": secrets.token_urlsafe(24)}
    assert env.client.get(url, headers=wrong_service).status_code == 401
    assert env.client.get(url, headers=env.hub(None)).status_code == 401
    now = int(time.time())
    for changes in ({"iss": "https://other.example.com"}, {"aud": "another-audience"}, {"typ": "refresh"},
                    {"exp": now - 3600}, {"sub": ""}):
        assert env.client.get(url, headers=env.hub(alice, **changes)).status_code == 401, changes
    forged = AuthServer().token(alice)
    assert env.client.get(url, headers={**env.hub(None), "Authorization": f"Bearer {forged}"}).status_code == 401
    assert env.client.get(url, headers={**env.hub(None), "Authorization": "Bearer not.a.token"}).status_code == 401


def test_unknown_releases_kinds_and_an_unconfigured_service_token(env, tmp_path):
    package_id = env.package()
    env.upload(package_id, zip_fixture())
    alice = env.hub(f"kbs.{TENANT}.alice")
    for release in ("1.0.0", "9-9-9", "latest"):
        assert env.client.get(f"{API}/packages/{package_id}/releases/{release}", headers=alice).status_code == 404
    snapshots = env.client.get(f"{API}/packages/{package_id}/releases?kind=evaluation_snapshot", headers=alice)
    assert snapshots.json() == {"items": [], "total": 0, "offset": 0, "limit": 20, "next_offset": None}
    assert env.client.get(f"{API}/packages/{package_id}/releases?kind=draft", headers=alice).status_code == 400
    assert env.client.get(f"{API}/packages/pkg_000000000000/releases", headers=alice).status_code == 404
    unconfigured = Env(tmp_path / "other", service_token="")
    with unconfigured.client:
        response = unconfigured.client.get(f"{API}/packages", headers=unconfigured.hub(f"kbs.{TENANT}.alice"))
        assert response.status_code == 503
