"""The deployment's MinerU setting in the DA platform knowledge service (contract 9.9): settings.mineru_config."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from test_adapter import FakeDa

from da_kb_adapter import app as app_mod
from da_kb_adapter import mineru as mineru_mod
from da_kb_adapter.app import DaKb, create_app
from da_kb_adapter.mineru import Mineru

SETTING = {"enabled": True, "api_url": "https://mineru.example.com:8000", "mode": "vlm"}
DEPLOYMENT = {"enabled": True, "api_url": "https://host.docker.internal:18732", "mode": "pipeline"}


class MemoryRows:
    """``settings.mineru_config`` held in memory."""

    def __init__(self, row: dict | None = None) -> None:
        self.row = row
        self.puts: list[dict] = []

    async def get(self) -> dict | None:
        return self.row

    async def put(self, row: dict) -> None:
        self.row = row
        self.puts.append(row)

    async def aclose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def mineru_health(monkeypatch):
    monkeypatch.setattr(mineru_mod, "_transport", httpx.MockTransport(
        lambda request: httpx.Response(200, json={"status": "healthy", "version": "3.4.5"})))


def _client(monkeypatch, rows: MemoryRows) -> TestClient:
    monkeypatch.setenv("DA_KB_ADAPTER_KEY", "adapter-key")
    monkeypatch.setenv("DA_KB_EXTRA_FILE_TYPES", "pdf,docx")
    app_mod.get_settings.cache_clear()
    backend = DaKb(httpx.AsyncClient(base_url="https://da.example.com", transport=httpx.MockTransport(FakeDa())))
    service = Mineru(rows, DEPLOYMENT)
    return TestClient(create_app(backend, service), headers={"Authorization": "Bearer adapter-key"})


def test_until_a_setting_is_handed_over_the_platform_configuration_shows(monkeypatch):
    rows = MemoryRows()
    with _client(monkeypatch, rows) as c:
        body = c.get("/v1/mineru").json()
        caps = c.get("/v1/capabilities").json()
    assert body["source"] == "deployment" and body["api_url"] == DEPLOYMENT["api_url"]
    assert "mineru.settings" in caps["features"]
    # the deployment's DAP_EXTRA_FILE_TYPES still decide
    assert "pdf" in caps["file_types"] and "png" not in caps["file_types"]


def test_a_handed_over_setting_becomes_the_row_the_platform_reads(monkeypatch):
    rows = MemoryRows()
    with _client(monkeypatch, rows) as c:
        r = c.put("/v1/mineru", json=SETTING)
        caps = c.get("/v1/capabilities").json()
    assert r.status_code == 200
    assert r.json() == {
        **SETTING,
        "source": "settings",
        "status": {"available": True, "version": "3.4.5", "message": None},
    }
    assert rows.row == {"mode": "remote", "enabled": True, "apiUrl": "https://mineru.example.com:8000",
                        "defaultBackend": "vlm-auto-engine", "source": "kb-suite", "kbSuiteMode": "vlm"}
    assert {"pdf", "pptx", "png"} <= set(caps["file_types"])


def test_turning_mineru_off_writes_a_disabled_row_and_drops_its_file_types(monkeypatch):
    rows = MemoryRows()
    with _client(monkeypatch, rows) as c:
        body = c.put("/v1/mineru", json={"enabled": False, "api_url": "", "mode": "pipeline"}).json()
        caps = c.get("/v1/capabilities").json()
    assert rows.row["mode"] == "disabled" and rows.row["enabled"] is False and "apiUrl" not in rows.row
    assert body["enabled"] is False and body["status"]["message"] == "未开启"
    assert "pdf" not in caps["file_types"] and "png" not in caps["file_types"]


def test_a_row_written_by_someone_else_is_not_taken_for_the_saved_setting(monkeypatch):
    rows = MemoryRows({"mode": "remote", "enabled": True, "apiUrl": "https://mineru.example.org/api"})
    with _client(monkeypatch, rows) as c:
        assert c.get("/v1/mineru").json()["source"] == "deployment"


def test_bad_settings_are_refused_and_nothing_is_written(monkeypatch):
    rows = MemoryRows()
    with _client(monkeypatch, rows) as c:
        for bad in ({"enabled": True, "api_url": ""}, {"enabled": True, "api_url": "javascript:alert(1)"},
                    {"enabled": True, "api_url": "https://mineru.example.com", "mode": "hybrid-http-client"}):
            assert c.put("/v1/mineru", json=bad).status_code == 400, bad
        assert c.post("/v1/mineru/test", json={"api_url": "https://mineru.example.com"}).json()["available"]
    assert rows.puts == []


def test_without_the_platform_database_the_feature_is_not_declared(monkeypatch):
    monkeypatch.setenv("DA_KB_ADAPTER_KEY", "adapter-key")
    app_mod.get_settings.cache_clear()
    backend = DaKb(httpx.AsyncClient(base_url="https://da.example.com", transport=httpx.MockTransport(FakeDa())))
    with TestClient(create_app(backend), headers={"Authorization": "Bearer adapter-key"}) as c:
        assert "mineru.settings" not in c.get("/v1/capabilities").json()["features"]
        assert c.get("/v1/mineru").status_code == 501
