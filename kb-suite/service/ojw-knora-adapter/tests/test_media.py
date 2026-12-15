"""MinerU, speech-to-text, video understanding, and scanned-PDF OCR through ojw-knora-adapter's public routes."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess

import httpx
import pytest
from test_adapter import FakeOjw, adapter_client, fake, token_path  # noqa: F401

from kb_provider_kit import media_check
from kb_provider_kit.media_config import get_settings
from kb_provider_kit.parsing import asr_client, mineru_client, video_client
from ojw_knora_adapter import media as ojw_media
from ojw_knora_adapter.media import ORIGINALS_DIR, Media, pdf_needs_ocr


def _scanned_pdf() -> bytes:
    """Minimal valid 1-page PDF with a non-empty drawing stream and no text layer (triggers OCR_REQUIRED)."""

    stream = b"q 100 0 0 100 0 0 cm 0 0 1 1 re f Q"
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objs:
        offsets.append(len(out))
        out += obj
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _text_pdf() -> bytes:
    """Minimal valid 1-page PDF with extractable text."""

    stream = b"BT /F1 12 Tf 10 100 Td (Hello OJW) Tj ET"
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        b"4 0 obj\n<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objs:
        offsets.append(len(out))
        out += obj
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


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
            return httpx.Response(202, json={"task_id": "demo"})
        if path == "/tasks/demo":
            return httpx.Response(200, json={"status": "completed"})
        if path == "/tasks/demo/result":
            return httpx.Response(200, json={"md_content": "synthetic OCR text"})
        if path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        if path == "/v1/audio/transcriptions":
            assert b"RIFF" in request.content
            return httpx.Response(200, json={"segments": [{"start": 1, "end": 2, "text": "synthetic speech"}]})
        assert path == "/v1/chat/completions"
        image = json.loads(request.content)["messages"][0]["content"][1]["image_url"]["url"]
        assert image.startswith("data:image/jpeg;base64,")
        return httpx.Response(200, json={"choices": [{"message": {"content": "synthetic frame"}}]})

    for module in (ojw_media, mineru_client, media_check, asr_client, video_client):
        monkeypatch.setattr(module, "_transport", httpx.MockTransport(model))
    monkeypatch.setattr(mineru_client, "POLL_INTERVAL_S", 0)
    yield called
    get_settings.cache_clear()


def test_pdf_needs_ocr_distinguishes_scan_and_text_pdf():
    assert pdf_needs_ocr(_scanned_pdf()) is True
    assert pdf_needs_ocr(_text_pdf()) is False


def test_mineru_image_and_scanned_pdf_are_parsed_and_keep_originals(client, fake, services, tmp_path):
    assert {"mineru.settings", "media.settings"} <= set(client.get("/v1/capabilities").json()["features"])
    png_data = base64.b64decode(media_check.probe_png().split(",")[1])
    assert client.post("/v1/kbs/ojw_kb1/documents", files={"file": ("synthetic.png", png_data)}).status_code == 415

    r = client.put("/v1/mineru", json={"enabled": True, "api_url": "https://ocr.example.com", "mode": "hybrid"})
    assert r.status_code == 200 and r.json()["status"]["available"] is True
    assert "png" in client.get("/v1/capabilities").json()["file_types"]

    resp = client.post("/v1/kbs/ojw_kb1/documents", files={"file": ("synthetic.png", png_data, "image/png")})
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    assert (doc["file_name"], doc["file_type"], doc["file_size"]) == ("synthetic.png", "png", len(png_data))
    assert b"synthetic OCR text" in fake.uploads["u1"]["data"]
    assert fake.uploads["u1"]["name"] == "synthetic.png.transcript.md"
    assert client.get(f"/v1/documents/{doc['id']}/file").content == png_data
    assert client.delete(f"/v1/documents/{doc['id']}").is_success

    before = services.count("/tasks")
    scan = _scanned_pdf()
    resp_pdf = client.post("/v1/kbs/ojw_kb1/documents", files={"file": ("scan.pdf", scan, "application/pdf")})
    assert resp_pdf.status_code == 201, resp_pdf.text
    doc_pdf = resp_pdf.json()
    assert (doc_pdf["file_name"], doc_pdf["file_type"], doc_pdf["file_size"]) == ("scan.pdf", "pdf", len(scan))
    assert services.count("/tasks") == before
    assert fake.uploads["u1"]["data"] == scan
    assert doc_pdf["parse_status"] == "pending"

    # Regular text PDF still goes directly to OJW without calling MinerU
    before = services.count("/tasks")
    text_pdf = _text_pdf()
    resp_txt = client.post("/v1/kbs/ojw_kb1/documents", files={"file": ("normal.pdf", text_pdf, "application/pdf")})
    assert resp_txt.status_code == 201
    assert services.count("/tasks") == before
    assert fake.uploads["u1"]["name"] == "normal.pdf"


def test_audio_and_video_settings_and_cleanup(client, fake, services, tmp_path):
    def types():
        return set(client.get("/v1/capabilities").json()["file_types"])

    assert not {"wav", "mp4"} & types()
    assert client.put("/v1/media/asr", json={"enabled": True, "model": "whisper-1", "api_url": ""}).is_success
    assert Media(str(tmp_path / "state")).current("asr").model == "whisper-1"
    assert {"wav", "mp4"} <= types()

    wav = media_check.silence_wav()
    resp = client.post("/v1/kbs/ojw_kb1/documents", files={"file": ("synthetic.wav", wav, "audio/wav")})
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    assert doc["file_name"] == "synthetic.wav" and doc["file_type"] == "wav"
    assert b"[00:01] synthetic speech" in fake.uploads["u1"]["data"]
    assert client.get(f"/v1/documents/{doc['id']}/file").content == wav

    assert client.delete(f"/v1/documents/{doc['id']}").status_code == 204
    assert not list((tmp_path / "state" / ORIGINALS_DIR).iterdir())


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires ffmpeg and ffprobe")
def test_short_silent_video_with_only_vision_enabled(client, fake, services, tmp_path):
    clip = tmp_path / "synthetic.mp4"
    ffmpeg_bin = shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
    subprocess.run(  # NOSONAR(S4721): fixed argument list with resolved executable path, no shell
        [ffmpeg_bin, "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=32x32:r=10",
         "-t", "0.3", "-c:v", "mpeg4", str(clip)],
        check=True,
    )
    assert client.put("/v1/media/video", json={"enabled": True, "model": "vision-demo", "api_url": ""}).is_success
    assert "mp4" in client.get("/v1/capabilities").json()["file_types"]
    resp = client.post("/v1/kbs/ojw_kb1/documents", files={"file": (clip.name, clip.read_bytes(), "video/mp4")})
    assert resp.status_code == 201, resp.text
    assert b"synthetic frame" in fake.uploads["u1"]["data"]
    assert "/v1/audio/transcriptions" not in services
