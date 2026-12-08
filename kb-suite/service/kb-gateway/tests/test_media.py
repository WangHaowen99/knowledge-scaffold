"""Speech-to-text and video-understanding settings (contract 9.10): saved in the gateway, handed to the backends."""

from __future__ import annotations

import json
import os

from conftest import auth, make_client

ASR = {"enabled": True, "api_url": "https://asr.example.com:9000/", "model": "whisper-1", "api_key": "asr-secret"}


def _media_backend(providers):
    providers["kbs"].features.append("media.settings")
    return providers["kbs"]


def test_the_page_opens_without_asking_any_backend_and_status_asks_each(env, providers, tmp_path, monkeypatch):
    _media_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        before = len(providers["kbs"].calls)
        body = c.get("/v1/media/asr", headers=auth()).json()
        assert len(providers["kbs"].calls) == before
        status = c.get("/v1/media/video/status", headers=auth()).json()
        assert c.get("/v1/media/music", headers=auth()).status_code == 404
    assert body["kind"] == "asr" and body["saved"] is None
    assert {b["id"]: b["supported"] for b in body["backends"]} == {"kbs": True, "wk": False}
    by_id = {b["id"]: b for b in status["backends"]}
    assert by_id["kbs"]["current"]["source"] == "deployment"
    assert "不使用" in by_id["wk"]["error"]


def test_saving_keeps_the_key_private_and_hands_the_setting_over(env, providers, tmp_path, monkeypatch):
    kbs = _media_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        r = c.put("/v1/media/asr", headers=auth(), json=ASR)
        assert r.status_code == 200
        saved = {"enabled": True, "api_url": "https://asr.example.com:9000", "model": "whisper-1", "api_key": "******"}
        assert r.json()["saved"] == saved
        assert {b["id"]: b for b in r.json()["backends"]}["kbs"]["current"]["source"] == "settings"
        # the page sends the mask back to keep the key; changing the model keeps it
        r = c.put("/v1/media/asr", headers=auth(), json={**ASR, "model": "whisper-large", "api_key": "******"})
        assert r.json()["saved"]["api_key"] == "******"
        assert c.get("/v1/media/asr", headers=auth()).json()["saved"]["model"] == "whisper-large"
    path = tmp_path / "state" / "media-asr.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["api_key"] == "asr-secret" and stored["model"] == "whisper-large"
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    puts = [call for call in kbs.calls if call[0] == "PUT" and call[1] == "/v1/media/asr"]
    # the backend gets the real key, the page never does
    assert puts[-1][2]["body"]["api_key"] == "asr-secret"
    assert not [call for call in providers["wk"].calls if call[1].startswith("/v1/media")]


def test_the_connection_test_uses_the_saved_key_for_the_mask(env, providers, tmp_path, monkeypatch):
    _media_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        c.put("/v1/media/video", headers=auth(), json={"enabled": True, "api_url": "", "model": "vision", "api_key": "v-key"})
        body = c.post("/v1/media/video/test", headers=auth(),
                      json={"api_url": "", "api_key": "******", "model": "vision"}).json()
    status = {b["id"]: b for b in body["backends"]}["kbs"]["status"]
    assert status["available"] is True and status["asked"] == "" and status["key"] == "v-key"
    # the backend calls the model the way parsing will, so it needs its name
    assert status["model"] == "vision"


def test_saving_reads_the_backends_capabilities_again(env, providers, tmp_path, monkeypatch):
    kbs = _media_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        kbs.calls.clear()
        c.put("/v1/media/asr", headers=auth(), json=ASR)
    after_put = [call[1] for call in kbs.calls]
    # the file types it takes change with the setting (audio and video once speech to text is on)
    assert after_put.index("/v1/media/asr") < after_put.index("/v1/capabilities")


def test_settings_that_cannot_work_are_refused_and_not_saved(env, providers, tmp_path, monkeypatch):
    _media_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        for bad in ({"enabled": True, "api_url": "https://asr.example.com", "model": ""},
                    {"enabled": True, "api_url": "sftp://asr.example.com", "model": "m"},
                    {"enabled": True, "api_url": "https://localhost:9000", "model": "m"},
                    {"enabled": True, "api_url": "https://asr.example.com?x=1", "model": "m"},
                    {"enabled": "yes", "model": "m"}, ["x"]):
            assert c.put("/v1/media/asr", headers=auth(), json=bad).status_code == 400, bad
        # turning it off needs nothing else
        assert c.put("/v1/media/asr", headers=auth(), json={"enabled": False}).status_code == 200


def test_only_a_managing_key_reads_or_changes_the_settings(env, providers, tmp_path, monkeypatch):
    _media_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        assert c.get("/v1/media/asr", headers=auth("mcp-key")).status_code == 403
        assert c.put("/v1/media/asr", headers=auth("mcp-key"), json=ASR).status_code == 403
        assert c.post("/v1/media/asr/test", headers=auth("mcp-key"), json={"api_url": ""}).status_code == 403
    assert not (tmp_path / "state" / "media-asr.json").exists()


def test_a_backend_that_comes_back_gets_the_saved_settings_again(env, providers, tmp_path, monkeypatch):
    kbs = _media_backend(providers)
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        c.put("/v1/media/asr", headers=auth(), json=ASR)
    kbs.calls.clear()
    # a new gateway process (same state directory) hands the setting over when the backend is reachable
    with make_client(env, providers, tmp_path, monkeypatch):
        pass
    puts = [call for call in kbs.calls if call[0] == "PUT" and call[1] == "/v1/media/asr"]
    assert puts and puts[-1][2]["body"]["api_key"] == "asr-secret"
    assert not [call for call in kbs.calls if call[1] == "/v1/media/video" and call[0] == "PUT"]


def test_both_backends_advertise_the_configured_types_on_save_and_reconnect(env, providers, tmp_path, monkeypatch):
    def types(client):
        return {b["id"]: set(b["file_types"]) for b in client.get("/v1/backends", headers=auth()).json()["items"]}

    for backend in providers.values():
        backend.features.extend(["media.settings", "mineru.settings"])
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        for kind, setting in [("mineru", {"enabled": True, "api_url": "https://ocr.example.com", "mode": "pipeline"}),
                              ("media/video", {"enabled": True, "api_url": "", "model": "vision-demo"}),
                              ("media/asr", {**ASR, "api_key": ""})]:
            result = c.put(f"/v1/{kind}", headers=auth(), json=setting)
            assert result.is_success and all(b["supported"] for b in result.json()["backends"])
        assert types(c) == {backend: {"md", "png", "wav", "mp4"} for backend in ("wk", "kbs")}
        assert c.put("/v1/media/asr", headers=auth(), json={"enabled": False}).is_success
        assert all("mp4" in formats and "wav" not in formats for formats in types(c).values())
    # A new backend process starts before the gateway has handed the saved settings back to it.
    for backend in providers.values():
        backend.media["video"]["enabled"] = backend.mineru["enabled"] = False
    with make_client(env, providers, tmp_path, monkeypatch) as c:
        assert types(c) == {backend: {"md", "png", "mp4"} for backend in ("wk", "kbs")}
