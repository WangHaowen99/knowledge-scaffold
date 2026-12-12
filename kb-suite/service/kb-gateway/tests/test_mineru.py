"""The deployment-wide MinerU setting (contract 9.9): saved in the gateway, handed to the backends that take it."""

from __future__ import annotations

import asyncio
import json

from conftest import auth, make_client

from kb_gateway.deps import state

SETTING = {"enabled": True, "api_url": "https://mineru.example.com:8000/", "mode": "hybrid"}


def _mineru_backend(providers):
    providers["kbs"].features.append("mineru.settings")
    return providers["kbs"]


def test_before_anything_is_saved_each_backend_shows_its_own_configuration(env, providers, tmp_path, monkeypatch):
    _mineru_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        before = len(providers["kbs"].calls)
        body = c.get("/v1/mineru", headers=auth()).json()
        # the page opens without asking any backend
        assert len(providers["kbs"].calls) == before
        status = c.get("/v1/mineru/status", headers=auth()).json()
    assert body["saved"] is None and body["modes"] == ["pipeline", "hybrid", "vlm"] and body["checks"] == {}
    assert {b["id"]: b["supported"] for b in body["backends"]} == {"kbs": True, "wk": False}
    by_id = {b["id"]: b for b in status["backends"]}
    assert by_id["kbs"]["supported"] and by_id["kbs"]["current"]["source"] == "deployment"
    assert not by_id["wk"]["supported"] and "不使用" in by_id["wk"]["error"]
    # nothing saved: nothing handed over at start
    assert not [c for c in providers["kbs"].calls if c[0] == "PUT" and c[1] == "/v1/mineru"]


def test_saving_keeps_the_setting_and_hands_it_to_every_backend_that_takes_it(env, providers, tmp_path, monkeypatch):
    kbs = _mineru_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        r = c.put("/v1/mineru", json=SETTING, headers=auth())
        assert r.status_code == 200
        saved = {"enabled": True, "api_url": "https://mineru.example.com:8000", "mode": "hybrid"}
        assert r.json()["saved"] == saved
        by_id = {b["id"]: b for b in r.json()["backends"]}
        assert by_id["kbs"]["current"]["source"] == "settings" and by_id["kbs"]["current"]["status"]["available"]
        assert c.get("/v1/mineru", headers=auth()).json()["saved"] == saved
    assert json.loads((tmp_path / "state" / "mineru.json").read_text(encoding="utf-8")) == saved
    puts = [call for call in kbs.calls if call[0] == "PUT" and call[1] == "/v1/mineru"]
    assert puts[-1][2]["body"] == saved
    assert not [call for call in providers["wk"].calls if call[1].startswith("/v1/mineru")]


def test_a_setting_that_cannot_work_is_refused_and_not_saved(env, providers, tmp_path, monkeypatch):
    _mineru_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        for bad in ({"enabled": True, "api_url": "", "mode": "pipeline"},
                    {"enabled": True, "api_url": "sftp://mineru.example.com", "mode": "pipeline"},
                    {"enabled": True, "api_url": "https://user@mineru.example.com", "mode": "pipeline"},
                    {"enabled": True, "api_url": "https://mineru.example.com", "mode": "fast"},
                    {"enabled": True, "api_url": "https://127.0.0.1:18732", "mode": "pipeline"},
                    {"enabled": True, "api_url": "https://localhost:8000", "mode": "pipeline"},
                    {"enabled": "yes", "api_url": "https://mineru.example.com"}, ["x"]):
            assert c.put("/v1/mineru", json=bad, headers=auth()).status_code == 400, bad
        # turning MinerU off needs no address
        assert c.put(
            "/v1/mineru", json={"enabled": False, "api_url": "", "mode": "pipeline"}, headers=auth(),
        ).status_code == 200


def test_only_a_managing_key_reads_or_changes_the_setting(env, providers, tmp_path, monkeypatch):
    _mineru_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        assert c.get("/v1/mineru", headers=auth("mcp-key")).status_code == 403
        assert c.put("/v1/mineru", json=SETTING, headers=auth("mcp-key")).status_code == 403
        assert c.post(
            "/v1/mineru/test", json={"api_url": "https://mineru.example.com"}, headers=auth("mcp-key"),
        ).status_code == 403
    assert not (tmp_path / "state" / "mineru.json").exists()


def test_the_connection_test_asks_each_backend_from_its_own_network(env, providers, tmp_path, monkeypatch):
    _mineru_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        r = c.post("/v1/mineru/test", json={"api_url": "https://mineru.example.com:8000/"}, headers=auth())
        assert r.status_code == 200
        by_id = {b["id"]: b for b in r.json()["backends"]}
        assert by_id["kbs"]["status"] == {"available": True, "version": "3.4.5", "message": None,
                                          "asked": "https://mineru.example.com:8000"}
        assert "status" not in by_id["wk"]
        # kept: the page shows the last test of this address when it opens again
        kept = c.get("/v1/mineru", headers=auth()).json()["checks"]["https://mineru.example.com:8000"]["connectivity"]
        assert kept["tested_at"] == r.json()["tested_at"] and kept["backends"] == r.json()["backends"]
        assert c.post("/v1/mineru/test", json={"api_url": ""}, headers=auth()).status_code == 400


def test_unreachable_connection_test_marks_all_modes_unavailable(env, providers, tmp_path, monkeypatch):
    _mineru_backend(providers)
    providers["kbs"].mineru_test_status = {"available": False, "version": None, "message": "连不上 MinerU：ConnectError"}
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        r = c.post("/v1/mineru/test", json={"api_url": "https://mineru.example.com:8000/"}, headers=auth())
        assert r.status_code == 200
        modes = c.get("/v1/mineru", headers=auth()).json()["checks"]["https://mineru.example.com:8000"]["modes"]
        for mode in ("pipeline", "hybrid", "vlm"):
            assert modes[mode]["supported"] is False
            assert "ConnectError" in modes[mode]["message"]


def test_a_backend_that_comes_back_gets_the_saved_setting_again(env, providers, tmp_path, monkeypatch):
    kbs = _mineru_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        c.put("/v1/mineru", json=SETTING, headers=auth())
        registry = state().registry
        kbs.down = True
        asyncio.run(registry.refresh())
        kbs.down = False
        kbs.mineru = {"enabled": False, "api_url": "", "mode": "pipeline", "source": "deployment", "status": {}}
        asyncio.run(registry.refresh())
    assert kbs.mineru["source"] == "settings" and kbs.mineru["api_url"] == "https://mineru.example.com:8000"


def test_a_saved_setting_is_handed_over_when_the_gateway_starts(env, providers, tmp_path, monkeypatch):
    kbs = _mineru_backend(providers)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "mineru.json").write_text(
        json.dumps({"enabled": True, "api_url": "https://mineru.example.com", "mode": "vlm"}),
        encoding="utf-8",
    )
    with make_client(env, providers, tmp_path, monkeypatch):
        pass
    assert kbs.mineru["mode"] == "vlm" and kbs.mineru["source"] == "settings"
