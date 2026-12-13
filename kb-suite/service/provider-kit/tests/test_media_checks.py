"""Synthetic media probes retain upstream parser fixes after the native backend is retired."""

import asyncio
import json

import httpx

from kb_provider_kit import media_check
from kb_provider_kit.media_settings import MediaService
from kb_provider_kit.parsing import asr_client, video_client


def test_omni_model_uses_input_audio_for_probe_and_transcription(monkeypatch):
    service = MediaService("asr", True, "https://models.example.com", "qwen3-omni-30b-a3b-thinking", "", "settings")
    calls = []

    def answer(request):
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        part = body["messages"][0]["content"][1]
        assert body["model"] == service.model
        assert part["type"] == "input_audio"
        assert part["input_audio"]["format"] == "wav"
        assert part["input_audio"]["data"].startswith("data:audio/wav;base64,")
        calls.append(request.url.path)
        return httpx.Response(200, json={"choices": [{"message": {"content": "synthetic omni speech"}}]})

    monkeypatch.setattr(asr_client, "_transport", httpx.MockTransport(answer))
    tested = asyncio.run(media_check.check(service))
    assert tested["available"] and "/chat/completions" in tested["message"]
    parsed = asyncio.run(asr_client.transcribe("synthetic.wav", media_check.silence_wav(), service))
    assert parsed.markdown == "synthetic omni speech" and parsed.engine == "asr"
    assert len(calls) == 2


def test_transient_read_timeout_is_retried_once_for_status_and_check(monkeypatch):
    monkeypatch.setattr(media_check, "REACH_RETRY_DELAY_S", 0)
    monkeypatch.setattr(media_check, "CHECK_RETRY_DELAY_S", 0)
    attempts: dict[str, int] = {}

    def flaky(request):
        kind = "models" if request.url.path.endswith("/models") else "chat"
        attempt = attempts.get(kind, 0) + 1
        attempts[kind] = attempt
        if attempt == 1:
            raise httpx.ReadTimeout("synthetic transient timeout")
        if kind == "models":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"choices": [{"message": {"content": "red"}}]})

    monkeypatch.setattr(media_check, "_transport", httpx.MockTransport(flaky))
    monkeypatch.setattr(video_client, "_transport", httpx.MockTransport(flaky))
    service = MediaService("video", True, "https://vision.example.com/v1", "vlm-demo", "", "settings")
    assert asyncio.run(media_check.reachable(service)) == {"available": True, "message": None}
    assert attempts.get("models") == 2
    assert asyncio.run(media_check.check(service))["available"] is True
    assert attempts.get("chat") == 2


def test_chat_only_service_without_transcription_reports_whisper_requirement(monkeypatch):
    def missing(request):
        assert request.url.path == "/v1/audio/transcriptions"
        return httpx.Response(404)

    monkeypatch.setattr(asr_client, "_transport", httpx.MockTransport(missing))
    service = MediaService("asr", True, "https://models.example.com/v1", "chat-only", "", "settings")
    result = asyncio.run(media_check.check(service))
    assert result["available"] is False and "Whisper" in result["message"]
