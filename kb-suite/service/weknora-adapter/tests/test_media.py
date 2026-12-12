"""Synthetic parser services and originals, uploaded through the adapter's public routes."""

import base64
import json
import shutil
import subprocess

import httpx
import pytest
from test_adapter import adapter_client  # noqa: F401
from test_mineru import MineruWeKnora

from kb_provider_kit import media_check
from kb_provider_kit.media_config import get_settings
from kb_provider_kit.parsing import asr_client, mineru_client, video_client
from weknora_adapter import mineru as wk_mineru
from weknora_adapter.media import ORIGINALS_DIR, SETTINGS_FILE, Media


@pytest.fixture
def fake():
    return MineruWeKnora()


@pytest.fixture
def services(monkeypatch):
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://models.example.com/v1")
    monkeypatch.setenv("KBS_ASR_ENABLED", "false")
    get_settings.cache_clear()
    called = []

    def model(request):
        path = request.url.path
        called.append(path)
        if path == "/health":
            return httpx.Response(200, json={"status": "healthy", "version": "3.4.5"})
        if path == "/tasks":
            assert b"synthetic.png" in request.content and b"pipeline" in request.content
            return httpx.Response(202, json={"task_id": "demo"})
        if path == "/tasks/demo":
            return httpx.Response(200, json={"status": "completed"})
        if path == "/tasks/demo/result":
            return httpx.Response(200, json={"md_content": "synthetic OCR"})
        if path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        if path == "/v1/audio/transcriptions":
            assert b"RIFF" in request.content
            return httpx.Response(200, json={"segments": [{"start": 1, "end": 2, "text": "synthetic speech"}]})
        assert path == "/v1/chat/completions"
        image = json.loads(request.content)["messages"][0]["content"][1]["image_url"]["url"]
        assert image.startswith("data:image/jpeg;base64,")
        return httpx.Response(200, json={"choices": [{"message": {"content": "synthetic frame"}}]})

    for module in (wk_mineru, mineru_client, media_check, asr_client, video_client):
        monkeypatch.setattr(module, "_transport", httpx.MockTransport(model))
    monkeypatch.setattr(mineru_client, "POLL_INTERVAL_S", 0)
    yield called
    get_settings.cache_clear()


def upload(client, fake, name, data, *, chunked):
    if chunked:
        begin = client.post("/v1/uploads", json={"kb_id": "wk_kb1", "file_name": name, "file_size": len(data),
                                                 "folder_path": "demo"}).json()
        upload_id = begin["upload_id"]
        assert client.put(f"/v1/uploads/{upload_id}/parts/0", content=data).is_success
        response = client.post(f"/v1/uploads/{upload_id}/complete")
    else:
        response = client.post("/v1/kbs/wk_kb1/documents", data={"folder_path": "demo"},
                               files={"file": (name, data, "application/octet-stream")})
    assert response.status_code == 201, response.text
    doc = response.json()
    assert (doc["file_name"], doc["title"], doc["file_size"]) == (name, name, len(data))
    upload_body = next(c[2]["raw"] for c in reversed(fake.calls) if c[1].endswith("/knowledge/file"))
    assert f"demo/{name}.transcript.md".encode() in upload_body
    assert data not in upload_body
    doc_id = doc["id"]
    path = f"/v1/documents/{doc_id}/file"
    assert client.get(path).content == data
    part = client.get(path, headers={"Range": "bytes=0-3"})
    assert part.status_code == 206 and part.content == data[:4]
    return doc, upload_body


def test_mineru_image_becomes_searchable_text_without_weknora_multimodal(client, fake, services):
    name = "synthetic.png"
    data = base64.b64decode(media_check.probe_png().split(",")[1])
    assert client.post("/v1/kbs/wk_kb1/documents", files={"file": (name, data)}).status_code == 415
    assert client.put("/v1/mineru", json={"enabled": True, "api_url": "https://ocr.example.com",
                                         "mode": "pipeline"}).is_success
    assert "png" in client.get("/v1/capabilities").json()["file_types"]
    doc, text = upload(client, fake, name, data, chunked=False)
    assert b"synthetic OCR" in text and doc["file_type"] == "png"
    fake.hits = [{"id": "c9", "knowledge_id": "k9", "knowledge_base_id": "kb1", "score": 1,
                  "knowledge_filename": name + ".transcript.md", "content": "synthetic OCR"}]
    result = client.post("/v1/search", json={"query": "synthetic", "kb_ids": ["wk_kb1"]}).json()
    assert result["items"][0]["file_name"] == name


def test_speech_setting_survives_restart_and_chunked_upload_keeps_the_original(client, fake, services, tmp_path):
    def types():
        return set(client.get("/v1/capabilities").json()["file_types"])

    assert not {"wav", "mp4"} & types()
    setting = {"enabled": True, "model": "whisper-1", "api_url": ""}
    assert client.put("/v1/media/asr", json=setting).is_success
    assert Media(str(tmp_path / "state")).current("asr").model == "whisper-1"
    assert {"wav", "mp4"} <= types()
    name = "synthetic.wav"
    doc, text = upload(client, fake, name, media_check.silence_wav(), chunked=True)
    assert b"[00:01] synthetic speech" in text and doc["file_type"] == "wav"
    assert client.put("/v1/media/asr", json={"enabled": False}).is_success
    assert not {"wav", "mp4"} & types()
    assert client.delete(f"/v1/documents/{doc['id']}").status_code == 204
    assert not list((tmp_path / "state" / ORIGINALS_DIR).iterdir())


def test_changing_one_setting_preserves_the_other_from_an_earlier_install(client, services, tmp_path):
    root = tmp_path / "state"
    root.mkdir(exist_ok=True)
    previous = {"enabled": True, "api_url": "", "model": "vision-demo", "api_key": ""}
    (root / SETTINGS_FILE).write_text(json.dumps({"video": previous}), encoding="utf-8")
    assert client.put("/v1/media/asr", json={"enabled": True, "api_url": "", "model": "whisper-1"}).is_success
    after = Media(str(root))
    assert after.current("video").setting() == previous and after.current("asr").enabled


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires ffmpeg and ffprobe")
def test_short_silent_video_is_indexed_with_only_vision_enabled(client, fake, services, tmp_path):
    clip = tmp_path / "synthetic.mp4"
    ffmpeg_bin = shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
    subprocess.run(  # NOSONAR(S4721): fixed argument list with resolved executable path, no shell
        [ffmpeg_bin, "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=32x32:r=10",
         "-t", "0.3", "-c:v", "mpeg4", str(clip)],
        check=True,
    )
    assert client.put("/v1/media/video", json={"enabled": True, "model": "vision-demo", "api_url": ""}).is_success
    types = client.get("/v1/capabilities").json()["file_types"]
    assert "mp4" in types and "wav" not in types
    doc, text = upload(client, fake, clip.name, clip.read_bytes(), chunked=True)
    assert doc["file_type"] == "mp4" and b"synthetic frame" in text
    assert "/v1/audio/transcriptions" not in services


def test_upstream_failure_discards_the_staged_original(client, fake, services, monkeypatch, tmp_path):
    client.put("/v1/media/asr", json={"enabled": True, "model": "whisper-1", "api_url": ""})
    real_call = type(fake).__call__

    def reject(instance, request):
        if request.url.path.endswith("/knowledge/file"):
            return httpx.Response(409, json={"message": "duplicate"})
        return real_call(instance, request)

    monkeypatch.setattr(type(fake), "__call__", reject)
    response = client.post("/v1/kbs/wk_kb1/documents", files={"file": ("synthetic.wav", media_check.silence_wav())})
    assert response.status_code == 409
    assert not list((tmp_path / "state" / ORIGINALS_DIR).iterdir())
