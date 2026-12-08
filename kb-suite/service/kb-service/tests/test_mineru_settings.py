"""The deployment-wide MinerU setting kb-gateway hands over (contract 9.9): saved, read by parsing, checked."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from kb_service import mineru_settings
from kb_service.parsing import mineru_client, parse_file, supported_types

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class SettingsTable:
    """``parser_settings`` held in memory: the SQL kb-service sends for it, nothing else."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def __call__(self, kind: str, sql: str, args: tuple):
        if "FROM parser_settings" in sql:
            return self.rows.get(args[0])
        if sql.startswith("INSERT INTO parser_settings"):
            self.rows[args[0]] = args[1]
            return None
        raise AssertionError(f"unexpected SQL: {sql}")


@pytest.fixture
def table(fake_pool, monkeypatch):
    monkeypatch.setattr(mineru_settings, "_cache", None)
    rows = SettingsTable()
    fake_pool(rows)
    return rows


@pytest.fixture
def deployment(monkeypatch):
    from kb_service.config import get_settings

    for key in ("KBS_MINERU_ENABLED", "KBS_MINERU_API_URL", "KBS_MINERU_BACKEND"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


def test_without_a_saved_setting_the_deployment_variables_apply(table, deployment):
    mineru = asyncio.run(mineru_settings.current())
    assert (mineru.enabled, mineru.source) == (False, "deployment")


def test_a_saved_setting_wins_and_turns_into_the_mineru_backend(table, deployment, monkeypatch):
    asyncio.run(mineru_settings.save({"enabled": True, "api_url": "https://mineru.example.com", "mode": "hybrid"}))
    assert table.rows["mineru"]["mode"] == "hybrid"
    monkeypatch.setattr(mineru_settings, "TTL_S", 0)
    mineru = asyncio.run(mineru_settings.current())
    assert (mineru.enabled, mineru.api_url, mineru.backend, mineru.source) == (
        True, "https://mineru.example.com", "hybrid-auto-engine", "settings")
    assert "png" in supported_types(deployment, mineru)


def test_parsing_reads_the_saved_address_and_mode(table, deployment, monkeypatch):
    asyncio.run(mineru_settings.save({"enabled": True, "api_url": "https://mineru.example.com", "mode": "vlm"}))
    forms: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            forms.append(request.content)
            return httpx.Response(202, json={"task_id": "t1"})
        if request.url.path.endswith("/result"):
            return httpx.Response(200, json={"results": {"x": {"md_content": "合成文字"}}})
        return httpx.Response(200, json={"status": "completed"})

    monkeypatch.setattr(mineru_client, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(mineru_client, "POLL_INTERVAL_S", 0.01)
    result = asyncio.run(parse_file("scan.png", PNG))
    assert result.engine == "mineru-vlm-auto-engine" and b"vlm-auto-engine" in forms[0]


@pytest.mark.parametrize("body, reason", [
    ({"enabled": True, "api_url": "", "mode": "pipeline"}, "访问地址"),
    ({"enabled": True, "api_url": "file:///etc/passwd", "mode": "pipeline"}, "http"),
    ({"enabled": True, "api_url": "https://user@mineru.example.com", "mode": "pipeline"}, "用户名"),
    ({"enabled": True, "api_url": "https://mineru.example.com", "mode": "turbo"}, "解析模式"),
    ({"enabled": True, "api_url": "https://127.0.0.1:18732", "mode": "pipeline"}, "host.docker.internal"),
    ({"enabled": True, "api_url": "https://localhost:8000", "mode": "pipeline"}, "host.docker.internal"),
    ({"enabled": 1, "api_url": "https://mineru.example.com"}, "enabled"),
])
def test_a_setting_that_cannot_work_is_refused(body, reason):
    with pytest.raises(mineru_settings.SettingError) as info:
        mineru_settings.check_setting(body)
    assert reason in str(info.value)


def test_the_probe_names_mineru_4_and_unreachable_addresses(monkeypatch):
    def v4(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/health":
            return httpx.Response(200, json={"status": "ok", "version": "4.0.1"})
        return httpx.Response(404)

    monkeypatch.setattr(mineru_settings, "_transport", httpx.MockTransport(v4))
    status = asyncio.run(mineru_settings.probe("https://mineru.example.com"))
    assert not status["available"] and "4.x" in status["message"]

    def healthy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "healthy", "version": "3.4.5"})

    monkeypatch.setattr(mineru_settings, "_transport", httpx.MockTransport(healthy))
    assert asyncio.run(mineru_settings.probe("https://mineru.example.com")) == {
        "available": True, "version": "3.4.5", "message": None}

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(mineru_settings, "_transport", httpx.MockTransport(refused))
    assert "连不上" in asyncio.run(mineru_settings.probe("https://mineru.example.com"))["message"]


def test_the_api_saves_and_shows_the_setting(api_client, table, deployment, monkeypatch):
    monkeypatch.setattr(mineru_settings, "_transport", httpx.MockTransport(
        lambda request: httpx.Response(200, json={"status": "healthy", "version": "3.4.5"})))
    r = api_client.put(
        "/v1/mineru", json={"enabled": True, "api_url": "https://mineru.example.com/", "mode": "pipeline"},
    )
    assert r.status_code == 200
    assert r.json() == {
        "enabled": True,
        "api_url": "https://mineru.example.com",
        "mode": "pipeline",
        "source": "settings",
        "status": {"available": True, "version": "3.4.5", "message": None},
    }
    assert api_client.get("/v1/mineru").json()["source"] == "settings"
    assert api_client.put("/v1/mineru", json={"enabled": True, "api_url": "", "mode": "pipeline"}).status_code == 400
    assert api_client.post("/v1/mineru/test", json={"api_url": "https://mineru.example.com"}).json()["available"]
    assert "mineru.settings" in api_client.get("/v1/capabilities").json()["features"]
