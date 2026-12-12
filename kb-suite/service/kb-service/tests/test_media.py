"""Speech-to-text and video-understanding services kb-gateway hands over (contract 9.10).

Kept, used for audio and video, tested with a real call. Synthetic recordings and services only; ffmpeg and the model
services are faked.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from kb_service import media_check, media_settings
from kb_service.parsing import AUDIO_TYPES, VIDEO_TYPES, ParseError, asr_client, parse_file, video_client
from kb_service.parsing.asr_client import Segment
from kb_service.parsing.video_client import Scene, scenes_of, similar, video_markdown

ASR = {"enabled": True, "api_url": "https://asr.example.com/v1", "model": "whisper-large", "api_key": "asr-secret"}
VISION = {"enabled": True, "api_url": "https://vision.example.com", "model": "vision-model", "api_key": ""}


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
    from kb_service import mineru_settings

    monkeypatch.setattr(media_settings, "_cache", {})
    monkeypatch.setattr(mineru_settings, "_cache", None)
    rows = SettingsTable()
    fake_pool(rows)
    return rows


@pytest.fixture
def deployment(monkeypatch):
    from kb_service.config import get_settings

    for key in ("KBS_ASR_ENABLED", "KBS_ASR_API_URL", "KBS_ASR_MODEL", "KBS_LLM_BASE_URL", "KBS_LLM_API_KEY",
                "KBS_MINERU_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


# ---- settings ------------------------------------------------------------------------------------


def test_until_a_setting_is_saved_speech_follows_kbs_asr_and_video_is_off(table, deployment, monkeypatch):
    from kb_service.config import get_settings

    monkeypatch.setenv("KBS_ASR_ENABLED", "true")
    monkeypatch.setenv("KBS_ASR_API_URL", "https://asr.example.com/v1")
    get_settings.cache_clear()
    asr = asyncio.run(media_settings.current("asr"))
    video = asyncio.run(media_settings.current("video"))
    assert (asr.source, asr.usable, asr.model) == ("deployment", True, "whisper-1")
    assert (video.source, video.usable) == ("deployment", False)


def test_a_saved_setting_wins_keeps_its_key_behind_a_mask_and_falls_back_on_the_main_model(table, deployment,
                                                                                             monkeypatch):
    from kb_service.config import get_settings

    saved = asyncio.run(media_settings.save("asr", dict(ASR)))
    assert saved.source == "settings" and saved.usable
    # the page sends the mask back to keep the key
    again = asyncio.run(media_settings.save("asr", {**ASR, "model": "whisper-turbo", "api_key": media_settings.MASK}))
    assert again.api_key == "asr-secret" and table.rows["media_asr"]["api_key"] == "asr-secret"
    # an empty address uses kb-service's own main model service and its key
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setenv("KBS_LLM_API_KEY", "llm-secret")
    get_settings.cache_clear()
    main = asyncio.run(media_settings.save("video", {**VISION, "api_url": ""}))
    assert main.endpoint() == ("https://llm.example.com/v1", "llm-secret") and main.usable


@pytest.mark.parametrize("body, reason", [
    ({"enabled": True, "api_url": "https://asr.example.com", "model": ""}, "模型名"),
    ({"enabled": True, "api_url": "http://127.0.0.1:9000", "model": "m"}, "host.docker.internal"),
    ({"enabled": True, "api_url": "", "model": "m"}, "KBS_LLM_BASE_URL"),
    ({"enabled": "yes", "model": "m"}, "enabled"),
])
def test_a_setting_that_cannot_work_is_refused(deployment, body, reason):
    with pytest.raises(media_settings.SettingError, match=reason):
        media_settings.check_setting("asr", body)


# ---- what kb-service takes, and the API ----------------------------------------------------------


def test_audio_and_video_are_taken_only_while_their_service_is_on(table, deployment):
    from kb_service.parsing import current_supported_types

    assert not (AUDIO_TYPES | VIDEO_TYPES) & asyncio.run(current_supported_types())
    asyncio.run(media_settings.save("video", dict(VISION)))
    taken = asyncio.run(current_supported_types())
    assert VIDEO_TYPES <= taken and not AUDIO_TYPES & taken
    asyncio.run(media_settings.save("asr", dict(ASR)))
    assert AUDIO_TYPES | VIDEO_TYPES <= asyncio.run(current_supported_types())


def test_the_api_keeps_the_setting_hides_the_key_and_tests_with_a_real_call(api_client, table, deployment,
                                                                            monkeypatch):
    calls: list[httpx.Request] = []

    def service(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        if request.url.host == "chat-only.example.com":
            return httpx.Response(404, text="")
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "", "segments": []})
        return httpx.Response(200, json={"choices": [{"message": {"content": "红色"}}]})

    for module in (media_check, asr_client, video_client):
        monkeypatch.setattr(module, "_transport", httpx.MockTransport(service))
    r = api_client.put("/v1/media/asr", json=ASR)
    assert r.status_code == 200
    assert r.json() == {"enabled": True, "api_url": "https://asr.example.com/v1", "model": "whisper-large",
                        "api_key": "******", "source": "settings", "status": {"available": True, "message": None}}
    assert "media.settings" in api_client.get("/v1/capabilities").json()["features"]
    assert {"mp3", "mp4"} <= set(api_client.get("/v1/capabilities").json()["file_types"])
    # 测试: the saved key stands behind the mask; a silence goes to the Whisper-compatible endpoint
    ok = api_client.post("/v1/media/asr/test", json={**ASR, "api_key": "******"}).json()
    assert ok["available"] is True and "/audio/transcriptions" in ok["message"]
    assert str(calls[-1].url) == "https://asr.example.com/v1/audio/transcriptions"
    assert calls[-1].headers["authorization"] == "Bearer asr-secret" and b"RIFF" in calls[-1].content
    missing = api_client.post("/v1/media/asr/test",
                              json={"api_url": "https://chat-only.example.com/v1", "model": "chat-only"}).json()
    assert missing["available"] is False and "Whisper" in missing["message"]
    seen = api_client.post("/v1/media/video/test", json=VISION).json()
    assert seen["available"] is True and str(calls[-1].url) == "https://vision.example.com/v1/chat/completions"
    sent = json.loads(calls[-1].content)
    assert sent["chat_template_kwargs"] == {"enable_thinking": False} and "stream" not in sent
    assert api_client.get("/v1/media/music").status_code == 404


# ---- video ---------------------------------------------------------------------------------------


def test_similar_descriptions_make_one_scene_that_runs_to_the_next():
    # words are runs of two or more Chinese characters (as in DA): descriptions that list the same things match
    a = "会议室，三个人，讨论图表，白板"
    b = "会议室，三个人，讨论图表，白板，投影"
    c = "户外，停车场，两辆汽车"
    assert similar(a, b) and not similar(a, c) and not similar("[帧分析失败]", a)
    scenes = scenes_of([(0, a), (30, b), (60, c)], 95)
    assert [(s.start, s.end) for s in scenes] == [(0, 60), (60, 95)]
    assert scenes[0].description == b


def test_the_transcript_lines_go_to_the_scene_they_start_in():
    scenes = [Scene(0, 60, "会议室"), Scene(60, 95, "停车场")]
    lines = [Segment(2.0, 5.5, "大家好。"), Segment(61.0, 64.0, "我们出发吧。"), Segment(None, None, "没有时间的一句")]
    markdown, blocks = video_markdown("培训.mp4", 95, "1280x720", scenes, lines)
    assert markdown.startswith("# 视频：培训.mp4\n\n时长 01:35，分辨率 1280x720")
    first, second = markdown.index("## 场景1"), markdown.index("## 场景2")
    assert first < markdown.index("[00:02] 大家好。") < second < markdown.index("[01:01] 我们出发吧。")
    assert markdown.endswith("## 转写\n\n没有时间的一句")
    # each scene and each timed line is a block that takes the player to its time
    located = {markdown[b.start:b.end]: b.locator for b in blocks}
    assert located["[00:02] 大家好。"] == {"type": "video", "time_start": 2.0, "time_end": 5.5}
    assert located["## 场景2（01:00-01:35）\n\n停车场"] == {"type": "video", "time_start": 60, "time_end": 95}


def _fake_ffmpeg(monkeypatch, duration: float = 65.0, sound: bool = True) -> list[tuple[str, ...]]:
    ran: list[tuple[str, ...]] = []

    async def run(*args: str, timeout: float = 0) -> bytes:
        ran.append(args)
        if args[0] == "ffprobe":
            streams = [{"codec_type": "video", "width": 1280, "height": 720}]
            if sound:
                streams.append({"codec_type": "audio"})
            return json.dumps({"format": {"duration": str(duration)}, "streams": streams}).encode()
        output = Path(args[-2] if args[-1] == "-y" else args[-1])
        if output.name.startswith("frame_"):
            count = int(args[args.index("-frames:v") + 1])
            for i in range(1, count + 1):
                (output.parent / f"frame_{i:04d}.jpg").write_bytes(b"\xff\xd8 synthetic frame")
            return b""
        if not sound:
            raise ParseError("parse_failed", "Output file does not contain any stream")
        output.write_bytes(b"RIFF" + b"\x00" * 64)
        return b""

    monkeypatch.setattr(video_client, "_run", run)
    monkeypatch.setattr(video_client.shutil, "which", lambda name: f"/usr/bin/{name}")
    return ran


def test_a_video_is_described_and_transcribed_with_the_saved_services(table, deployment, monkeypatch):
    ran = _fake_ffmpeg(monkeypatch)
    descriptions = iter(["会议室，三个人，讨论图表", "会议室，三个人，讨论图表，投影", "户外，停车场，两辆汽车"])
    frames: list[dict] = []

    def vision(request: httpx.Request) -> httpx.Response:
        frames.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": next(descriptions)}}]})

    def speech(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"language": "zh", "segments": [
            {"start": 1.0, "end": 3.0, "text": "大家好。"}, {"start": 50.0, "end": 52.0, "text": "看下一张。"}]})

    monkeypatch.setattr(video_client, "_transport", httpx.MockTransport(vision))
    monkeypatch.setattr(asr_client, "_transport", httpx.MockTransport(speech))
    asyncio.run(media_settings.save("video", dict(VISION)))
    asyncio.run(media_settings.save("asr", dict(ASR)))
    result = asyncio.run(parse_file("培训.mp4", b"\x00\x00\x00\x18ftypmp42 synthetic"))
    assert result.engine == "video"
    assert result.metadata == {"duration_s": 65.0, "scenes": 2, "transcript_lines": 2, "resolution": "1280x720",
                               "vision_model": "vision-model", "asr_model": "whisper-large"}
    # 65 s: a frame every 30 s, three frames, each described with its own prompt and the image
    assert len(frames) == 3 and frames[0]["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg")
    assert "第1/3帧" in frames[0]["messages"][0]["content"][0]["text"]
    assert "## 场景1（00:00-01:00）" in result.markdown and "[00:50] 看下一张。" in result.markdown
    # ffmpeg is called with argument lists: the file is one argument, whatever its name
    assert all(isinstance(a, str) for call in ran for a in call)


def test_speech_alone_turns_a_video_into_its_transcript(table, deployment, monkeypatch):
    _fake_ffmpeg(monkeypatch)
    monkeypatch.setattr(asr_client, "_transport", httpx.MockTransport(lambda r: httpx.Response(
        200, json={"segments": [{"start": 0.0, "end": 2.0, "text": "只有声音。"}]})))
    asyncio.run(media_settings.save("asr", dict(ASR)))
    result = asyncio.run(parse_file("录屏.mkv", b"synthetic"))
    assert "## 转写\n\n[00:00] 只有声音。" in result.markdown and result.metadata["scenes"] == 0


def test_a_video_without_any_service_or_any_content_is_refused_with_a_reason(table, deployment, monkeypatch):
    _fake_ffmpeg(monkeypatch, sound=False)
    with pytest.raises(ParseError, match="解析组件"):
        asyncio.run(parse_file("录屏.mp4", b"synthetic"))
    asyncio.run(media_settings.save("asr", dict(ASR)))
    with pytest.raises(ParseError) as found:
        asyncio.run(parse_file("无声.mp4", b"synthetic"))
    assert found.value.code == "empty_content"


def test_worker_uses_newly_enabled_audio_and_keeps_untimed_lines(table, deployment, monkeypatch):
    # The worker already checked the deployment default; a separate API process now saves the setting.
    assert not asyncio.run(media_settings.current("asr")).enabled
    table.rows["media_asr"] = {**ASR, "api_key": ""}
    segments = [{"text": "untimed"}, {"text": "timed", "start": 1, "end": 2}]
    monkeypatch.setattr(asr_client, "_transport", httpx.MockTransport(
        lambda request: httpx.Response(200, json={"segments": segments})))
    result = asyncio.run(parse_file("synthetic.wav", media_check.silence_wav()))
    assert result.markdown == "untimed\ntimed"
    assert len(result.source_blocks) == 1
    block = result.source_blocks[0]
    assert result.markdown[block.start:block.end] == "timed" and block.locator["time_start"] == 1


def test_qwen_audio_uses_the_same_chat_call_for_test_and_parse(api_client, table, deployment, monkeypatch):
    service = {"enabled": True, "api_url": "https://models.example.com", "model": "qwen2-audio", "api_key": ""}
    asyncio.run(media_settings.save("asr", service))
    calls = []

    def answer(request):
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "qwen2-audio"
        assert body["messages"][0]["content"][1]["audio_url"]["url"].startswith("data:audio/wav;base64,")
        calls.append(request.url.path)
        return httpx.Response(200, json={"choices": [{"message": {"content": "synthetic speech"}}]})

    monkeypatch.setattr(asr_client, "_transport", httpx.MockTransport(answer))
    tested = api_client.post("/v1/media/asr/test", json=service).json()
    assert tested["available"] and "/chat/completions" in tested["message"]
    assert asyncio.run(parse_file("synthetic.wav", media_check.silence_wav())).markdown == "synthetic speech"
    assert len(calls) == 2


def test_omni_model_uses_input_audio_chat_for_test_and_parse(api_client, table, deployment, monkeypatch):
    service = {
        "enabled": True,
        "api_url": "https://models.example.com",
        "model": "qwen3-omni-30b-a3b-thinking",
        "api_key": "",
    }
    asyncio.run(media_settings.save("asr", service))
    calls = []

    def answer(request):
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        part = body["messages"][0]["content"][1]
        assert body["model"] == "qwen3-omni-30b-a3b-thinking"
        assert part["type"] == "input_audio"
        assert part["input_audio"]["format"] == "wav"
        assert part["input_audio"]["data"].startswith("data:audio/wav;base64,")
        calls.append(request.url.path)
        return httpx.Response(200, json={"choices": [{"message": {"content": "synthetic omni speech"}}]})

    monkeypatch.setattr(asr_client, "_transport", httpx.MockTransport(answer))
    tested = api_client.post("/v1/media/asr/test", json=service).json()
    assert tested["available"] and "/chat/completions" in tested["message"]
    assert asyncio.run(parse_file("synthetic.wav", media_check.silence_wav())).markdown == "synthetic omni speech"
    assert len(calls) == 2


def test_upload_and_worker_use_the_same_speech_setting(api_client, table, deployment, fake_pool, monkeypatch, tmp_path):
    from kb_service import kb_config, pipeline, storage
    from test_documents import _row_from_insert

    documents = {}
    queued = []

    def handle(kind, sql, args):
        if sql.startswith("INSERT INTO documents"):
            doc = _row_from_insert(args)
            documents[doc["id"]] = doc
            return doc
        return table(kind, sql, args)

    async def enqueue(conn, kind, *, document_id, payload):
        queued.append(document_id)

    fake_pool(handle)
    monkeypatch.setattr(storage, "_root", lambda: tmp_path)
    monkeypatch.setattr(pipeline.jobs, "enqueue", enqueue)
    monkeypatch.setattr(media_check, "_transport", httpx.MockTransport(lambda r: httpx.Response(200)))
    wav = media_check.silence_wav()
    parse_service = httpx.MockTransport(lambda r: httpx.Response(200, json={"text": "synthetic speech"}))
    monkeypatch.setattr(asr_client, "_transport", parse_service)
    assert api_client.put("/v1/media/asr", json={**ASR, "api_key": ""}).is_success
    response = api_client.post("/v1/kbs/kb_demo/documents", files={"file": ("synthetic.wav", wav)})
    assert response.status_code == 201 and queued == [response.json()["id"]]
    doc = documents[queued[0]]
    assert storage.get_bytes(doc["storage_key"]) == wav
    parsed = asyncio.run(pipeline._parse(doc, kb_config.load(None)))
    assert parsed.engine == "asr" and parsed.markdown == "synthetic speech"


def test_transient_read_timeout_is_retried_once_for_status_and_check(monkeypatch):
    monkeypatch.setattr(media_check, "REACH_RETRY_DELAY_S", 0)
    monkeypatch.setattr(media_check, "CHECK_RETRY_DELAY_S", 0)
    attempts = {"models": 0, "chat": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            attempts["models"] += 1
            if attempts["models"] == 1:
                raise httpx.ReadTimeout("idle proxy dropped first packet")
            return httpx.Response(200, json={"data": []})
        attempts["chat"] += 1
        if attempts["chat"] == 1:
            raise httpx.ReadTimeout("idle proxy dropped first packet")
        return httpx.Response(200, json={"choices": [{"message": {"content": "红色"}}]})

    monkeypatch.setattr(media_check, "_transport", httpx.MockTransport(flaky))
    monkeypatch.setattr(video_client, "_transport", httpx.MockTransport(flaky))
    service = media_settings.MediaService("video", True, "https://vision.example.com/v1", "vlm-demo", "", "settings")
    assert asyncio.run(media_check.reachable(service)) == {"available": True, "message": None}
    assert attempts["models"] == 2
    checked = asyncio.run(media_check.check(service))
    assert checked["available"] is True and attempts["chat"] == 2
