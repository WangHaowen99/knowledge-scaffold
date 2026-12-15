"""Speech-to-text and video-understanding settings in the DA platform knowledge service (contract 9.10)."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_adapter import FakeDa

from da_kb_adapter import app as app_mod
from da_kb_adapter import media as media_mod
from da_kb_adapter.app import DaKb, create_app
from da_kb_adapter.media import Media

# what kbsuite.sh up-dap writes (dap/providers.py): the main model, no speech or video service
DEPLOYED = {
    "providers": [
        {"id": "main-llm", "name": "main-llm", "type": "openai-compatible", "endpoint": "https://llm.example.com/v1",
         "apiKey": "main-secret", "model": "chat-model", "enabled": True},
    ],
    "defaults": {"main": "main-llm", "summarizer": "main-llm", "vlm": "", "audio_transcribe": "", "video_understand": ""},
}


class MemoryMediaRows:
    """``settings.providers`` and the ``asr`` mode held in memory."""

    def __init__(self, providers: dict | None = None, asr_mode: str | None = "disabled") -> None:
        self.providers = providers if providers is not None else {}
        self.asr_mode = asr_mode
        self.updates = 0

    async def read(self) -> tuple[dict, str | None]:
        return self.providers, self.asr_mode

    async def update(self, change, asr_mode: str | None) -> None:
        self.providers = change(self.providers)
        if asr_mode is not None:
            self.asr_mode = asr_mode
        self.updates += 1

    async def aclose(self) -> None:
        return None


@pytest.fixture
def probes(monkeypatch):
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.headers.get("authorization") == "Bearer wrong":
            return httpx.Response(401, json={"error": "invalid key"})
        # a chat-only service (no Whisper-compatible transcription), as many OpenAI-compatible model services are
        if request.url.host == "chat.example.com" and request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(404, text="")
        if request.url.path.endswith("/chat/completions") and b"audio_url" in request.content:
            return httpx.Response(400, json={"error": {"message": "Invalid value: audio_url."}})
        return httpx.Response(200, json={"data": [{"id": "whisper-1"}]})

    monkeypatch.setattr(media_mod, "_transport", httpx.MockTransport(answer))
    return asked


def _client(monkeypatch, rows: MemoryMediaRows) -> TestClient:
    monkeypatch.setenv("DA_KB_ADAPTER_KEY", "adapter-key")
    monkeypatch.delenv("DA_KB_EXTRA_FILE_TYPES", raising=False)
    app_mod.get_settings.cache_clear()
    backend = DaKb(httpx.AsyncClient(base_url="https://da.example.com", transport=httpx.MockTransport(FakeDa())))
    return TestClient(create_app(backend, media_service=Media(rows)), headers={"Authorization": "Bearer adapter-key"})


def test_before_anything_is_handed_over_both_services_are_off_and_no_media_files_are_offered(monkeypatch, probes):
    rows = MemoryMediaRows(DEPLOYED)
    with _client(monkeypatch, rows) as c:
        asr = c.get("/v1/media/asr").json()
        caps = c.get("/v1/capabilities").json()
    assert asr["enabled"] is False and asr["source"] == "deployment" and asr["status"]["message"] == "未开启"
    assert "media.settings" in caps["features"]
    assert "mp3" not in caps["file_types"] and "mp4" not in caps["file_types"]
    assert probes == []


def test_speech_to_text_points_the_role_at_a_provider_of_its_own_and_switches_the_asr_module_on(monkeypatch, probes):
    rows = MemoryMediaRows(DEPLOYED)
    setting = {"enabled": True, "api_url": "https://asr.example.com:9000/", "model": "whisper-1", "api_key": "asr-secret"}
    with _client(monkeypatch, rows) as c:
        body = c.put("/v1/media/asr", json=setting).json()
        caps = c.get("/v1/capabilities").json()
    assert body == {"enabled": True, "api_url": "https://asr.example.com:9000", "model": "whisper-1",
                    "api_key": "******", "source": "settings", "status": {"available": True, "message": None}}
    ours = next(p for p in rows.providers["providers"] if p["id"] == "kb-suite-asr")
    assert ours["endpoint"] == "https://asr.example.com:9000" and ours["apiKey"] == "asr-secret"
    assert ours["source"] == "kb-suite" and ours["enabled"] is True
    assert rows.providers["defaults"]["audio_transcribe"] == "kb-suite-asr"
    # the deployment's own entries stay
    assert rows.providers["defaults"]["main"] == "main-llm" and rows.providers["providers"][0]["id"] == "main-llm"
    assert rows.asr_mode == "remote"
    # probed the way the platform calls it: /v1 added, the key as a bearer token
    assert str(probes[-1].url) == "https://asr.example.com:9000/v1/models"
    assert probes[-1].headers["authorization"] == "Bearer asr-secret"
    assert {"mp3", "wav", "mp4", "mkv"} <= set(caps["file_types"])


def test_an_empty_address_uses_the_main_model_service_and_its_key(monkeypatch, probes):
    rows = MemoryMediaRows(DEPLOYED)
    with _client(monkeypatch, rows) as c:
        body = c.put("/v1/media/video", json={"enabled": True, "api_url": "", "model": "vision-model", "api_key": ""}).json()
        caps = c.get("/v1/capabilities").json()
    ours = next(p for p in rows.providers["providers"] if p["id"] == "kb-suite-video")
    assert ours["endpoint"] == "https://llm.example.com/v1" and ours["apiKey"] == "main-secret"
    assert rows.providers["defaults"]["video_understand"] == "kb-suite-video"
    # what the user entered is shown back, not the main service's key
    assert body["api_url"] == "" and body["api_key"] == "" and body["enabled"] is True
    # the ASR module is not touched for video
    assert rows.asr_mode == "disabled"
    assert "mp4" in caps["file_types"] and "mp3" not in caps["file_types"]


def test_a_masked_key_keeps_the_saved_one_and_turning_off_clears_the_role(monkeypatch, probes):
    rows = MemoryMediaRows(DEPLOYED)
    with _client(monkeypatch, rows) as c:
        c.put("/v1/media/asr", json={"enabled": True, "api_url": "https://asr.example.com", "model": "m", "api_key": "k1"})
        c.put("/v1/media/asr", json={"enabled": True, "api_url": "https://asr.example.com", "model": "m2",
                                     "api_key": "******"})
        ours = next(p for p in rows.providers["providers"] if p["id"] == "kb-suite-asr")
        assert ours["apiKey"] == "k1" and ours["model"] == "m2"
        body = c.put("/v1/media/asr", json={"enabled": False, "api_url": "https://asr.example.com", "model": "m2",
                                            "api_key": "******"}).json()
    assert body["enabled"] is False and body["source"] == "settings" and body["model"] == "m2"
    assert rows.providers["defaults"]["audio_transcribe"] == "" and rows.asr_mode == "disabled"


def test_settings_that_cannot_work_are_refused(monkeypatch, probes):
    rows = MemoryMediaRows({"providers": [], "defaults": {}})
    with _client(monkeypatch, rows) as c:
        for bad in ({"enabled": True, "api_url": "https://asr.example.com", "model": ""},
                    {"enabled": True, "api_url": "sftp://asr.example.com", "model": "m"},
                    {"enabled": True, "api_url": "http://127.0.0.1:9000", "model": "m"},
                    {"enabled": "yes", "model": "m"}, ["x"]):
            assert c.put("/v1/media/asr", json=bad).status_code == 400, bad
        # no main model to fall back on
        r = c.put("/v1/media/video", json={"enabled": True, "api_url": "", "model": "m"})
        assert r.status_code == 400 and "主模型" in r.json()["error"]["message"]
        assert c.get("/v1/media/music").status_code == 404
    assert rows.updates == 0


def test_the_test_calls_the_service_once_the_way_parsing_will(monkeypatch, probes):
    rows = MemoryMediaRows(DEPLOYED)
    with _client(monkeypatch, rows) as c:
        ok = c.post("/v1/media/asr/test", json={"api_url": "https://asr.example.com", "api_key": "", "model": "whisper-1"}).json()
        speech = probes[-1]
        bad = c.post("/v1/media/asr/test",
                     json={"api_url": "https://asr.example.com", "api_key": "wrong", "model": "whisper-1"}).json()
        main = c.post("/v1/media/video/test", json={"api_url": "", "api_key": "", "model": "vision-model"}).json()
        vision = probes[-1]
        unnamed = c.post("/v1/media/video/test", json={"api_url": "", "api_key": ""}).json()
    # speech: a short silence to the Whisper-compatible endpoint, as multipart with the model
    assert ok["available"] is True and "whisper-1" in ok["message"]
    assert str(speech.url) == "https://asr.example.com/v1/audio/transcriptions"
    assert b'name="model"' in speech.content and b"whisper-1" in speech.content and b"RIFF" in speech.content
    assert bad["available"] is False and "401" in bad["message"]
    # video understanding: an image through chat completions, not streamed, on the main service when no address
    assert main["available"] is True
    assert str(vision.url) == "https://llm.example.com/v1/chat/completions"
    assert vision.headers["authorization"] == "Bearer main-secret"
    sent = json.loads(vision.content)
    assert sent["model"] == "vision-model" and "stream" not in sent
    assert sent["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert unnamed == {"available": False, "message": "先填写模型名再测试"}
    # a test saves nothing
    assert rows.updates == 0


def test_a_chat_only_service_is_reported_as_no_use_for_speech(monkeypatch, probes):
    rows = MemoryMediaRows(DEPLOYED)
    with _client(monkeypatch, rows) as c:
        whisper = c.post(
            "/v1/media/asr/test",
            json={"api_url": "https://chat.example.com/v1", "api_key": "", "model": "chat-only-model"},
        ).json()
        omni = c.post("/v1/media/asr/test",
                      json={"api_url": "https://chat.example.com/v1", "api_key": "", "model": "qwen3-omni-30b"}).json()
        qwen = c.post("/v1/media/asr/test",
                      json={"api_url": "https://chat.example.com/v1", "api_key": "", "model": "qwen2-audio-instruct"}).json()
    assert whisper["available"] is False and "/audio/transcriptions" in whisper["message"] and "404" in whisper["message"]
    # an Omni model goes through chat completions with input_audio
    assert omni["available"] is True and "/chat/completions" in omni["message"]
    omni_body = json.loads(probes[-2].content)
    assert omni_body["messages"][0]["content"][1]["type"] == "input_audio"
    # a Qwen-Audio model goes through chat completions with audio_url; the service's reason comes back
    assert str(probes[-1].url) == "https://chat.example.com/v1/chat/completions"
    assert qwen["available"] is False and "HTTP 400" in qwen["message"] and "audio_url" in qwen["message"]


def test_a_backend_without_the_platform_database_does_not_take_the_setting(monkeypatch):
    monkeypatch.setenv("DA_KB_ADAPTER_KEY", "adapter-key")
    app_mod.get_settings.cache_clear()
    backend = DaKb(httpx.AsyncClient(base_url="https://da.example.com", transport=httpx.MockTransport(FakeDa())))
    with TestClient(create_app(backend), headers={"Authorization": "Bearer adapter-key"}) as c:
        assert "media.settings" not in c.get("/v1/capabilities").json()["features"]
        assert c.get("/v1/media/asr").status_code == 501


def test_transient_read_timeout_is_retried_once_in_provider_kit(monkeypatch):
    from kb_provider_kit import media as kit

    monkeypatch.setattr(kit, "PROBE_RETRY_DELAY_S", 0)
    monkeypatch.setattr(kit, "CHECK_RETRY_DELAY_S", 0)
    attempts = {"models": 0, "transcribe": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            attempts["models"] += 1
            if attempts["models"] == 1:
                raise httpx.ReadTimeout("idle proxy drop")
            return httpx.Response(200, json={"data": []})
        attempts["transcribe"] += 1
        if attempts["transcribe"] == 1:
            raise httpx.ReadTimeout("idle proxy drop")
        return httpx.Response(200, json={"text": "", "segments": []})

    monkeypatch.setattr(media_mod, "_transport", httpx.MockTransport(flaky))
    rows = MemoryMediaRows(DEPLOYED)
    with _client(monkeypatch, rows) as c:
        saved = c.put(
            "/v1/media/asr",
            json={"enabled": True, "api_url": "https://asr.example.com", "model": "whisper-1", "api_key": ""},
        ).json()
        tested = c.post("/v1/media/asr/test", json={"api_url": "https://asr.example.com", "api_key": "",
                                                    "model": "whisper-1"}).json()
    assert saved["status"]["available"] is True and attempts["models"] == 2
    assert tested["available"] is True and attempts["transcribe"] == 2
