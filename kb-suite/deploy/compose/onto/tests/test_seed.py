"""seed.py against fake onto-hub and onto-data (httpx.MockTransport): idempotent connectors, no secret printed."""

from __future__ import annotations

import json
import secrets
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import seed  # noqa: E402


class FakeServices:
    def __init__(self, packages: list[dict], connectors: list[dict] | None = None, test_ok: bool = True) -> None:
        self.packages = packages
        self.connectors = list(connectors or [])
        self.test_ok = test_ok
        self.created: list[dict] = []
        self.tested: list[dict] = []
        self.keys: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.keys.append(request.headers.get("authorization", ""))
        route = (request.method, request.url.host, request.url.path)
        if route == ("GET", "hub.example.org", "/v1/packages"):
            return httpx.Response(200, json={"items": self.packages, "total": len(self.packages)})
        if route == ("GET", "data.example.org", "/v1/connectors"):
            return httpx.Response(200, json=self.connectors)
        if route == ("POST", "data.example.org", "/v1/connectors"):
            body = json.loads(request.content)
            item = {"id": f"con_{len(self.connectors) + 1:012d}", "name": body.get("name"), "type": body.get("type")}
            self.created.append(body)
            self.connectors.append(item)
            return httpx.Response(201, json=item)
        if route == ("POST", "data.example.org", "/v1/connectors/test"):
            self.tested.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": self.test_ok, "summary": "连接正常" if self.test_ok else "认证失败"})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no route"}})


def _env() -> dict[str, str]:
    return {
        "ONTOHUB_URL": "https://hub.example.org", "ONTODATA_URL": "https://data.example.org",
        "ONTOHUB_PLUGIN_KEY": secrets.token_hex(8), "ONTODATA_PLUGIN_KEY": secrets.token_hex(8),
        "ONTO_DEMO_PG_READER_PASSWORD": secrets.token_hex(8), "ONTO_DEMO_NEO4J_PASSWORD": secrets.token_hex(8),
    }


def _run(fake: FakeServices, env: dict[str, str]) -> tuple[int, str]:
    out: list[str] = []
    code = seed.main(env, out.append, httpx.MockTransport(fake.handle))
    return code, "".join(out)


PACKAGE = {"name": "换热站运维本体", "current_version": "1.3.0", "versions_count": 2}


def test_creates_both_connectors_with_the_password_from_the_environment() -> None:
    env = _env()
    fake = FakeServices([PACKAGE])
    code, out = _run(fake, env)
    assert code == seed.OK
    assert [c["name"] for c in fake.created] == ["运行数据库", "管网图谱"]
    assert fake.created[0]["secrets"] == {"password": env["ONTO_DEMO_PG_READER_PASSWORD"]}
    assert fake.created[1]["config"]["uri"] == "bolt://onto-demo-neo4j:7687"
    assert [t["connector_id"] for t in fake.tested] == ["con_000000000001", "con_000000000002"]
    for name in ("ONTO_DEMO_PG_READER_PASSWORD", "ONTO_DEMO_NEO4J_PASSWORD", "ONTOHUB_PLUGIN_KEY"):
        assert env[name] not in out
    assert "换热站运维本体 current 1.3.0" in out


def test_each_service_gets_its_own_key() -> None:
    env = _env()
    fake = FakeServices([PACKAGE])
    _run(fake, env)
    assert fake.keys[0] == f"Bearer {env['ONTOHUB_PLUGIN_KEY']}"
    assert set(fake.keys[1:]) == {f"Bearer {env['ONTODATA_PLUGIN_KEY']}"}


def test_existing_connectors_are_kept_and_only_tested() -> None:
    fake = FakeServices([PACKAGE], connectors=[{"id": "con_aaaaaaaaaaaa", "name": "运行数据库"},
                                               {"id": "con_bbbbbbbbbbbb", "name": "管网图谱"}])
    code, out = _run(fake, _env())
    assert code == seed.OK
    assert fake.created == []
    assert [t["connector_id"] for t in fake.tested] == ["con_aaaaaaaaaaaa", "con_bbbbbbbbbbbb"]
    assert out.count("exists") == 2


def test_empty_registry_and_failed_test_are_reported() -> None:
    fake = FakeServices([], test_ok=False)
    code, out = _run(fake, _env())
    assert code == seed.FAILED
    assert "no package registered" in out
    assert "test failed" in out


def test_missing_password_skips_the_connector() -> None:
    env = _env()
    env["ONTO_DEMO_NEO4J_PASSWORD"] = ""
    fake = FakeServices([PACKAGE])
    code, out = _run(fake, env)
    assert code == seed.FAILED
    assert [c["name"] for c in fake.created] == ["运行数据库"]
    assert "管网图谱 skipped" in out


def test_trust_layer_on_only_describes_the_connectors() -> None:
    env = _env()
    env["KBS_ONTO_TRUST_MODE"] = "required"
    fake = FakeServices([PACKAGE])
    code, out = _run(fake, env)
    assert code == seed.OK
    assert fake.keys == []
    assert "host=onto-demo-pg" in out
    assert env["ONTO_DEMO_PG_READER_PASSWORD"] not in out


def test_an_unreachable_service_fails_cleanly() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    out: list[str] = []
    code = seed.main(_env(), out.append, httpx.MockTransport(refuse))
    assert code == seed.FAILED
    assert out[-1].startswith("seed failed")
