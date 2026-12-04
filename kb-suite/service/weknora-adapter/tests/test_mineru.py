"""The deployment's MinerU setting in WeKnora (contract 9.9): tenant parser config, knowledge-base rules, checks."""

from __future__ import annotations

import json

import httpx
import pytest
from test_adapter import FakeWeKnora, adapter_client, ok  # noqa: F401  (imports the client fixture)

from weknora_adapter import mapping
from weknora_adapter import mineru as mineru_mod

SETTING = {"enabled": True, "api_url": "https://mineru.example.com:8000", "mode": "hybrid"}
# RFC 5737 documentation addresses: a MinerU on an internal network, that network, addresses outside it
INTERNAL_MINERU = "https://198.51.100.8:8000"  # NOSONAR(S1313) RFC 5737 documentation address
INTERNAL_NET = "198.51.100.0/24"  # NOSONAR(S1313) RFC 5737 documentation network
INSIDE_NET = "198.51.100.77"  # NOSONAR(S1313) RFC 5737 documentation address
OUTSIDE_NET = "203.0.113.1"  # NOSONAR(S1313) RFC 5737 documentation address
DOC_ADDRESS_A = "192.0.2.10"  # NOSONAR(S1313) RFC 5737 documentation address
DOC_ADDRESS_B = "203.0.113.9"  # NOSONAR(S1313) RFC 5737 documentation address


class MineruWeKnora(FakeWeKnora):
    """WeKnora with a tenant parser engine config and the parser engine status route."""

    def __init__(self) -> None:
        super().__init__()
        self.tenant: dict = {"mineru_language": "en"}
        self.engine = {"Name": "mineru", "Available": True, "UnavailableReason": ""}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if path == "/tenants/kv/parser-engine-config":
            if request.method == "PUT":
                self.calls.append(("PUT", path, {"body": json.loads(request.content)}))
                self.tenant = json.loads(request.content)
            return ok(self.tenant)
        if path == "/system/parser-engines":
            return httpx.Response(200, json={"code": 0, "data": [self.engine]})
        if path == "/knowledge-bases/kb1" and request.method == "PUT":
            self.kb = {**self.kb, "chunking_config": json.loads(request.content)["config"]["chunking_config"]}
        return super().__call__(request)


@pytest.fixture
def fake():
    return MineruWeKnora()


@pytest.fixture(autouse=True)
def mineru_health(monkeypatch):
    def health(request: httpx.Request) -> httpx.Response:
        if request.url.host == "mineru.example.com":
            return httpx.Response(200, json={"status": "healthy", "version": "3.4.5"})
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(mineru_mod, "_transport", httpx.MockTransport(health))


def _puts(fake, path):
    return [c for c in fake.calls if c[0] == "PUT" and c[1] == path]


def test_image_upload_keeps_native_payload_and_filename(client, fake):
    data = b"synthetic image payload"
    client.put("/v1/mineru", json=SETTING)
    response = client.post("/v1/kbs/wk_kb1/documents", files={"file": ("synthetic.png", data, "image/png")})
    assert response.status_code == 201
    upload = next(call for call in reversed(fake.calls) if call[1].endswith("/knowledge/file"))
    assert data in upload[2]["raw"]
    assert b'filename="synthetic.png"' in upload[2]["raw"]
    assert b"Content-Type: image/png" in upload[2]["raw"]
    assert b".image-ocr.pdf" not in upload[2]["raw"]


def test_unsupported_upload_is_rejected_before_calling_weknora(client, fake):
    response = client.post("/v1/kbs/wk_kb1/documents", files={"file": ("synthetic.mp4", b"synthetic", "video/mp4")})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_file_type"
    assert not any(call[1].endswith("/knowledge/file") for call in fake.calls)


def test_turning_mineru_on_sets_the_tenant_config_and_every_knowledge_base(client, fake, tmp_path):
    assert client.get("/v1/mineru").json()["source"] == "deployment"
    r = client.put("/v1/mineru", json=SETTING)
    assert r.status_code == 200
    assert r.json() == {
        **SETTING,
        "source": "settings",
        "status": {"available": True, "version": "3.4.5", "message": None},
    }
    assert fake.tenant == {"mineru_language": "en", "mineru_parse_method": "auto",
                           "mineru_endpoint": "https://mineru.example.com:8000", "mineru_model": "hybrid-auto-engine"}
    assert fake.kb["chunking_config"]["parser_engine_rules"] == [
        {"file_types": mineru_mod.FILE_TYPES, "engine": "mineru"},
    ]
    # FAQ knowledge bases are left alone
    assert not _puts(fake, "/knowledge-bases/faq1")
    assert json.loads((tmp_path / "state" / "mineru.json").read_text(encoding="utf-8")) == SETTING
    caps = client.get("/v1/capabilities").json()
    assert "mineru.settings" in caps["features"] and "png" in caps["file_types"]
    # a new knowledge base gets the rule too
    client.post("/v1/kbs", json={"name": "新库"})
    created = next(c for c in fake.calls if c[0] == "POST" and c[1] == "/knowledge-bases")
    assert created[2]["body"]["chunking_config"]["parser_engine_rules"][0]["engine"] == "mineru"


def test_turning_mineru_off_drops_the_rule_and_keeps_other_engines(client, fake):
    fake.kb["chunking_config"]["parser_engine_rules"] = [{"file_types": ["xlsx"], "engine": "markitdown"},
                                                        {"file_types": ["pdf"], "engine": "mineru"}]
    client.put("/v1/mineru", json={"enabled": False, "api_url": "", "mode": "pipeline"})
    assert fake.kb["chunking_config"]["parser_engine_rules"] == [{"file_types": ["xlsx"], "engine": "markitdown"}]
    assert not _puts(fake, "/tenants/kv/parser-engine-config")
    caps = client.get("/v1/capabilities").json()
    assert "png" not in caps["file_types"]
    # nothing to change: no PUT
    before = len(_puts(fake, "/knowledge-bases/kb1"))
    client.put("/v1/mineru", json={"enabled": False, "api_url": "", "mode": "pipeline"})
    assert len(_puts(fake, "/knowledge-bases/kb1")) == before


def test_weknora_refusing_an_internal_address_is_named(client, fake, monkeypatch):
    monkeypatch.setattr(mineru_mod, "_transport", httpx.MockTransport(
        lambda request: httpx.Response(200, json={"status": "healthy", "version": "3.4.5"})))
    fake.engine = {
        "Name": "mineru",
        "Available": False,
        "UnavailableReason": "ssrf: direct IP address access is not allowed",
    }
    body = client.put("/v1/mineru", json={**SETTING, "api_url": INTERNAL_MINERU}).json()
    assert not body["status"]["available"] and "KBS_MINERU_SSRF_ALLOW" in body["status"]["message"]
    test = client.post("/v1/mineru/test", json={"api_url": INTERNAL_MINERU}).json()
    assert not test["available"] and test["version"] == "3.4.5" and "KBS_MINERU_SSRF_ALLOW" in test["message"]


def test_an_allowed_internal_address_tests_fine(client, fake, monkeypatch):
    monkeypatch.setenv("WEKNORA_PARSE_ONLY_HOSTS", INTERNAL_NET)
    from weknora_adapter import client as client_mod

    client_mod.get_settings.cache_clear()
    monkeypatch.setattr(mineru_mod, "_transport", httpx.MockTransport(
        lambda request: httpx.Response(200, json={"status": "healthy", "version": "3.4.5"})))
    assert client.post("/v1/mineru/test", json={"api_url": INTERNAL_MINERU}).json()["available"]
    # and the adapter refuses URL imports that would go there
    r = client.post("/v1/kbs/wk_kb1/documents/url", json={"url": f"{INTERNAL_MINERU}/file_parse"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "url_not_allowed"


def test_bad_settings_are_refused(client):
    for bad in ({"enabled": True, "api_url": ""}, {"enabled": True, "api_url": "sftp://x.example.com"},
                {"enabled": True, "api_url": "https://mineru.example.com", "mode": "fast"}):
        assert client.put("/v1/mineru", json=bad).status_code == 400, bad
    assert client.post("/v1/mineru/test", json={"api_url": ""}).status_code == 400


@pytest.mark.parametrize("host, internal", [("127.0.0.1", True), (DOC_ADDRESS_A, True), (DOC_ADDRESS_B, True),
                                            ("host.docker.internal", True), ("localhost", True),
                                            ("mineru.example.com", False)])
def test_internal_hosts(host, internal, monkeypatch):
    # names resolve to nothing here: only literals and the fixed names count as internal
    monkeypatch.setattr(mapping.socket, "getaddrinfo", lambda *args, **kwargs: [])
    assert mapping.internal_host(host) is internal


def test_listed_hosts_take_names_wildcards_and_networks():
    entries = ["host.docker.internal", "*.mineru.example.com", INTERNAL_NET]
    assert mapping.listed_host("host.docker.internal", entries)
    assert mapping.listed_host("a.mineru.example.com", entries)
    assert mapping.listed_host(INSIDE_NET, entries)
    assert not mapping.listed_host(OUTSIDE_NET, entries)
