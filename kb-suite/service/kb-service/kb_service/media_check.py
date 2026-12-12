"""Whether a speech-to-text or video-understanding service works (contract 9.10).

A cheap reachability look for the status a dialog opens on, and one real call made the way parsing makes it for 测试.
"""

from __future__ import annotations

import asyncio
import base64
import io
import struct
import wave
import zlib

import httpx

from .media_settings import MediaService

REACH_TIMEOUT_S = 10.0
REACH_ATTEMPTS = 2
REACH_RETRY_DELAY_S = 0.25
CHECK_ATTEMPTS = 2
CHECK_RETRY_DELAY_S = 0.5
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None
_TRANSIENT_ERRORS = (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError)


def silence_wav(seconds: float = 1.0) -> bytes:
    """A short silent 16 kHz mono WAV, the smallest recording a transcription service takes."""

    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()


def probe_png(size: int = 32) -> str:
    """A plain red ``size`` x ``size`` PNG as a data URL (vision models refuse images under about 10 px)."""

    rows = b"".join(b"\x00" + b"\xff\x00\x00" * size for _ in range(size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def openai_base(url: str) -> str:
    stripped = url.rstrip("/")
    return stripped if stripped.endswith("/v1") else f"{stripped}/v1"


async def reachable(service: MediaService) -> dict:
    """``{"available", "message"}``: whether the service answers ``GET /models`` (no model is called).

    Retries once on transient transport errors (e.g. idle host-gateway proxy drops) with a fresh connection.
    """

    url, key = service.endpoint()
    if not url:
        return {"available": False, "message": "没有可用的服务地址"}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    target = f"{openai_base(url)}/models"
    last_exc: httpx.HTTPError | None = None
    response: httpx.Response | None = None
    for attempt in range(max(1, REACH_ATTEMPTS)):
        try:
            async with httpx.AsyncClient(transport=_transport, trust_env=False, timeout=REACH_TIMEOUT_S) as client:
                response = await client.get(target, headers=headers)
            break
        except _TRANSIENT_ERRORS as exc:
            last_exc = exc
            if attempt + 1 < REACH_ATTEMPTS:
                await asyncio.sleep(REACH_RETRY_DELAY_S)
        except httpx.HTTPError as exc:
            return {"available": False, "message": f"连不上：{type(exc).__name__}"}
    if response is None:
        return {"available": False, "message": f"连不上：{type(last_exc).__name__}"}
    if response.status_code in (401, 403):
        return {"available": False, "message": f"服务拒绝了密钥（HTTP {response.status_code}）"}
    if response.status_code >= 500:
        return {"available": False, "message": f"服务出错（HTTP {response.status_code}）"}
    if response.status_code == 200:
        return {"available": True, "message": None}
    return {"available": True, "message": f"服务可以访问，但没有模型列表接口（HTTP {response.status_code}），没有核对模型名"}


async def check(service: MediaService) -> dict:
    """``{"available", "message"}`` from one real call made as parsing makes it: a 1 s silence to
    ``/audio/transcriptions``, or a small image to ``/chat/completions``."""

    from .job_control import Defer
    from .parsing import ParseError
    from .parsing.asr_client import transcribe_body, uses_audio_chat
    from .parsing.video_client import describe_image

    if not service.endpoint()[0]:
        return {"available": False, "message": "没有可用的服务地址"}
    if not service.model:
        return {"available": False, "message": "先填写模型名再测试"}
    for attempt in range(max(1, CHECK_ATTEMPTS)):
        try:
            if service.kind == "asr":
                await transcribe_body("probe.wav", silence_wav(), service)
                path = "/chat/completions" if uses_audio_chat(service) else "/audio/transcriptions"
                return {"available": True, "message": f"已用模型 {service.model} 实际调用转写接口 {path}"}
            await describe_image(service, probe_png(), "图片是什么颜色？只回答颜色。", max_tokens=64)
            return {"available": True, "message": f"已用模型 {service.model} 实际调用对话接口 /chat/completions"}
        except Defer:
            return {"available": False, "message": "解析服务繁忙，请稍后再试"}
        except ParseError as exc:
            if exc.retriable and attempt + 1 < CHECK_ATTEMPTS:
                await asyncio.sleep(CHECK_RETRY_DELAY_S)
                continue
            if service.kind == "asr" and not uses_audio_chat(service) and "HTTP 404" in exc.message:
                return {"available": False,
                        "message": "这个服务没有 Whisper 兼容的转写接口 /audio/transcriptions（HTTP 404），请换成提供这个接口的转写服务"}
            return {"available": False, "message": exc.message}
        except _TRANSIENT_ERRORS as exc:
            if attempt + 1 < CHECK_ATTEMPTS:
                await asyncio.sleep(CHECK_RETRY_DELAY_S)
                continue
            return {"available": False, "message": f"连不上：{type(exc).__name__}"}
        except httpx.HTTPError as exc:
            return {"available": False, "message": f"连不上：{type(exc).__name__}"}
    return {"available": False, "message": "连不上服务"}
