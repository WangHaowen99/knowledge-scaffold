"""Fixtures for the registry tests.

- the demo package (``kb-suite/deploy/compose/onto/demo/package``, synthetic) built in memory;
- ``fixtures/change-lifecycle``: a trimmed copy of the synthetic example package of agent-solution
  (``common/knowledge-scaffold/examples/knowledge-engineering-tool-consumption-example``);
- ``hub``: an app over a temporary state directory with generated service keys, optional fake onto-data and
  kb-gateway (``httpx.MockTransport``) and a token minter for the trust modes.
"""

from __future__ import annotations

import functools
import importlib.util
import io
import json
import secrets
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from onto_kit.testing import TokenMinter

from onto_hub.app import create_app
from onto_hub.clients.data import DataClient
from onto_hub.clients.kbgw import KbgwClient
from onto_hub.config import Settings
from onto_hub.deps import build_access
from onto_hub.registry.events import EventHub
from onto_hub.registry.port import Registry
from onto_hub.registry.store import Store

HERE = Path(__file__).resolve().parent
DEMO_DIR = HERE.parents[3] / "deploy" / "compose" / "onto" / "demo" / "package"
SAMPLE_DIR = HERE / "fixtures" / "change-lifecycle"
DATA_URL = "https://onto-data.example.org"
KBGW_URL = "https://kb-gateway.example.org"


def _load_build():
    spec = importlib.util.spec_from_file_location("demo_package_build", DEMO_DIR / "build.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DEMO_BUILD = _load_build()


@pytest.fixture(scope="session")
def demo_zip() -> Callable[[str], bytes]:
    cache: dict[str, bytes] = {}

    def get(version: str) -> bytes:
        if version not in cache:
            cache[version] = DEMO_BUILD.build(version)
        return cache[version]

    return get


def zip_tree(directory: Path, root: str = "") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path in sorted(p for p in directory.rglob("*") if p.is_file()):
            name = path.relative_to(directory).as_posix()
            archive.writestr(f"{root}/{name}" if root else name, path.read_bytes())
    return out.getvalue()


@pytest.fixture(scope="session")
def sample_zip() -> bytes:
    return zip_tree(SAMPLE_DIR, "synthetic-change-lifecycle")


def materials() -> dict[str, dict[str, Any]]:
    return json.loads((DEMO_DIR / "materials.json").read_text(encoding="utf-8"))


@dataclass
class FakeData:
    """onto-data: mapping summary and mapping of every version (synthetic), dropping a package's mappings.

    ``up = False`` answers 503, ``reachable = False`` fails to connect.
    """

    up: bool = True
    reachable: bool = True
    calls: list[str] = field(default_factory=list)
    drops: list[httpx.Request] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if not self.reachable:
            raise httpx.ConnectError("onto-data is down", request=request)
        if not self.up:
            return httpx.Response(503, json={"error": {"code": "unavailable", "message": "down"}})
        if request.method == "DELETE" and request.url.path.endswith("/mapping"):
            self.drops.append(request)
            return httpx.Response(204)
        if request.url.path.endswith("/mapping/summary"):
            return httpx.Response(200, json={
                "attributes": {"mapped": 12, "total": 54, "pending": 2, "skipped": 0, "missing": 1},
                "objects": {"configured": 15, "total": 18},
                "connectors": [{"id": "con_pg", "name": "运行数据库", "tables": 5}]})
        if request.url.path.endswith("/mapping"):
            return httpx.Response(200, json={"objects": [{
                "key": "补水泵", "connector_id": "con_pg",
                "tables": [{"name": "pump_spec", "role": "primary"}, {"name": "pump_status", "role": "detail"}],
                "attributes": [{"key": "泵编号", "table": "pump_spec", "column": "pump_id", "status": "auto"},
                               {"key": "额定流量", "table": "pump_spec", "column": "rated_flow",
                                "status": "pending"}]}],
                "relations": [{"source": "补水泵", "label": "归属", "target": "换热站",
                               "join": {"from": ["pump_spec.station_no"], "to": ["station_info.station_no"]}}]})
        return httpx.Response(404, json={})


@dataclass
class FakeKbgw:
    """kb-gateway: one document that exists and one that was deleted.

    With ``kbs`` set it also lists those knowledge bases and the documents of ``docs`` (by knowledge base id, paged
    like knowledge-provider/v1 §5.2) and serves each of them by id; ``up = False`` answers 503.
    """

    calls: list[str] = field(default_factory=list)
    kbs: list[dict[str, Any]] | None = None
    docs: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    up: bool = True

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if not self.up:
            return httpx.Response(503, json={"error": {"code": "unavailable", "message": "down"}})
        if self.kbs is not None:
            listed = self._listed(request)
            if listed is not None:
                return listed
        if request.url.path == "/v1/documents/doc-p12":
            return httpx.Response(200, json={"id": "doc-p12", "kb_id": "kb-ops",
                                             "title": "一次网运行调度规程（2025 修订）.pdf",
                                             "folder_path": "运行规程/一次网"})
        if request.url.path == "/v1/kbs/kb-ops":
            return httpx.Response(200, json={"id": "kb-ops", "name": "换热站运维知识库"})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "gone"}})

    def _listed(self, request: httpx.Request) -> httpx.Response | None:
        path = request.url.path
        if path == "/v1/kbs":
            return httpx.Response(200, json={"items": self.kbs})
        for kb_id, docs in self.docs.items():
            if path == f"/v1/kbs/{kb_id}/documents":
                offset, limit = int(request.url.params.get("offset", 0)), int(request.url.params.get("limit", 100))
                return httpx.Response(200, json={"items": docs[offset:offset + limit], "total": len(docs)})
            for doc in docs:
                if path == f"/v1/documents/{doc['id']}":
                    return httpx.Response(200, json=doc)
        return None


@dataclass
class Hub:
    client: TestClient
    registry: Registry
    keys: dict[str, str]
    minter: TokenMinter
    data: FakeData | None
    kbgw: FakeKbgw | None

    def headers(self, key: str = "plugin", user: str | None = None, token: str | None = None) -> dict[str, str]:
        out = {"Authorization": f"Bearer {self.keys[key]}"}
        if user is not None:
            out["X-User-Id"] = user
        if token is not None:
            out["X-Delegation-Token"] = token
        return out

    def run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Await a registry coroutine on the app's event loop."""
        return self.client.portal.call(functools.partial(fn, *args, **kwargs))

    def token(self, user: str = "u1", scope: str = "onto:read onto:write onto:manage", **extra: Any) -> str:
        return self.minter.mint(audience="onto-hub", user=user, scope=scope, **extra)


@pytest.fixture
def make_hub(tmp_path):
    clients: list[TestClient] = []

    def make(*, mode: str = "off", with_data: bool = True, with_kbgw: bool = True) -> Hub:
        keys = {"plugin": secrets.token_hex(12), "agent": secrets.token_hex(12), "data": secrets.token_hex(12)}
        env = {"T_PLUGIN": keys["plugin"], "T_AGENT": keys["agent"], "T_DATA": keys["data"]}
        settings = Settings(keys="plugin=T_PLUGIN:read,write,manage;agent=T_AGENT:read,write;data=T_DATA:read",
                            trust_mode=mode, state_dir=str(tmp_path / f"state-{len(clients)}"))
        minter = TokenMinter()
        data = FakeData() if with_data else None
        kbgw = FakeKbgw() if with_kbgw else None
        data_client = kbgw_client = None
        if data is not None:
            data_client = DataClient(DATA_URL, secrets.token_hex(4), transport=httpx.MockTransport(data.handle))
        if kbgw is not None:
            kbgw_client = KbgwClient(KBGW_URL, secrets.token_hex(4), transport=httpx.MockTransport(kbgw.handle))
        registry = Registry(Store(settings.state_dir), data=data_client, kbgw=kbgw_client, events=EventHub())
        access = build_access(settings, env=env, verifier=minter.verifier("onto-hub") if mode != "off" else None)
        client = TestClient(create_app(settings, registry=registry, access=access))
        client.__enter__()
        clients.append(client)
        return Hub(client, registry, keys, minter, data, kbgw)

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def hub(make_hub) -> Hub:
    return make_hub()


def _upload(hub: Hub, package_id: str, data: bytes, *, kind: str = "release", parent: str | None = None,
            headers: dict[str, str] | None = None) -> httpx.Response:
    meta = {"kind": kind, "origin": {"kind": "modeling", "release_ref": "r1"}}
    if parent:
        meta["parent"] = parent
    return hub.client.post(f"/v1/packages/{package_id}/versions", headers=headers or hub.headers(),
                           data={"meta": json.dumps(meta)}, files={"file": ("p.zip", data, "application/zip")})


@pytest.fixture
def demo_dir() -> Path:
    return DEMO_DIR


@pytest.fixture
def upload():
    """Register a version with a multipart upload: ``upload(hub, package_id, zip_bytes, kind=, parent=)``."""
    return _upload


@pytest.fixture
def demo_package(hub, demo_zip) -> str:
    """The demo package registered as 1.0.0 (from 1.2.0) and 1.1.0 (from 1.3.0) with its materials."""
    created = hub.client.post("/v1/packages", headers=hub.headers(), json={"name": "换热站运维本体"})
    if created.status_code != 201:
        raise AssertionError(created.text)
    package_id = created.json()["id"]
    for version in ("1.2.0", "1.3.0"):
        uploaded = _upload(hub, package_id, demo_zip(version))
        if uploaded.status_code != 201:
            raise AssertionError(uploaded.text)

    for path, source in materials().items():
        hub.run(hub.registry.remember_material, package_id, path=path, source=source)
    return package_id
