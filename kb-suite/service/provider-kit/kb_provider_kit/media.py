"""The deployment-wide media parsing settings as knowledge backends take them (contract section 9.10).

Audio and video need two model services besides MinerU: speech to text (``asr``, for audio files and the sound
track of videos) and a vision model that describes video keyframes (``video``). The knowledge-base page saves
one setting per kind in kb-gateway, which hands it to every backend that declares ``media.settings``:
``{"enabled", "api_url", "model", "api_key"}``. Both are OpenAI-compatible services; an empty ``api_url`` means
the backend's own main model service (its address and key).

``api_key`` is never shown back: views carry ``"******"`` when one is kept and ``""`` when none is.
"""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import struct
import wave
import zlib
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import ProviderError

KINDS = {"asr": "语音转写", "video": "视频理解"}
MASK = "******"
PROBE_TIMEOUT_S = 10.0
PROBE_ATTEMPTS = 2
PROBE_RETRY_DELAY_S = 0.25
# a real call: a reasoning model may think before it answers
CHECK_TIMEOUT_S = 90.0
CHECK_ATTEMPTS = 2
CHECK_RETRY_DELAY_S = 0.5
_TRANSIENT_ERRORS = (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError)
MAX_URL_CHARS = 512
MAX_MODEL_CHARS = 200
MAX_KEY_CHARS = 1024
# names the address to use instead; a message for the user, not a request
LOOPBACK_HINT = "127.0.0.1 和 localhost 在容器里指的是服务自己：同一台机器上的服务请填 http://host.docker.internal:端口"  # NOSONAR(S5332)


def check_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise ProviderError(404, "not_found", f"没有这种媒体解析设置：{kind}")
    return kind


def check_url(value: Any, label: str = "服务") -> str:
    """An http(s) address without credentials, query or fragment, trailing ``/`` removed; "" when empty."""

    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if len(url) > MAX_URL_CHARS:
        raise ProviderError(400, "bad_request", f"{label}地址太长")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 -- raises on a port that is not a number
    except ValueError as exc:
        raise ProviderError(400, "bad_request", f"{label}地址不是合法的网址") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ProviderError(400, "bad_request", f"{label}地址要以 http:// 或 https:// 开头，并带上主机名")
    if _loopback(parts.hostname):
        raise ProviderError(400, "bad_request", LOOPBACK_HINT)
    if any((parts.username, parts.password, parts.query, parts.fragment)):
        raise ProviderError(400, "bad_request", f"{label}地址不能带用户名、密码、查询参数或锚点")
    return url


def check_setting(kind: str, body: Any) -> dict:
    """The setting the gateway hands over, checked: an enabled setting needs a model."""

    label = KINDS[kind]
    if not isinstance(body, dict):
        raise ProviderError(400, "bad_request", f"{label}设置必须是对象")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise ProviderError(400, "bad_request", "enabled 必须是 true 或 false")
    model = body.get("model") or ""
    key = body.get("api_key") or ""
    if not isinstance(model, str) or len(model.strip()) > MAX_MODEL_CHARS:
        raise ProviderError(400, "bad_request", "模型名必须是不超过 200 个字符的字符串")
    if not isinstance(key, str) or len(key) > MAX_KEY_CHARS:
        raise ProviderError(400, "bad_request", "密钥必须是不超过 1024 个字符的字符串")
    if enabled and not model.strip():
        raise ProviderError(400, "bad_request", f"开启{label}时要填写模型名")
    return {"enabled": enabled, "api_url": check_url(body.get("api_url"), label), "model": model.strip(),
            "api_key": key.strip()}


def masked(setting: dict) -> dict:
    """The setting as it may be shown: the key replaced by ``"******"`` (or ``""`` when there is none)."""

    return {**setting, "api_key": MASK if setting.get("api_key") else ""}


def openai_base(url: str) -> str:
    """The base the DA platform calls (``normalizeOpenAIEndpoint``): ``/v1`` added unless the address ends with it."""

    stripped = url.rstrip("/")
    return stripped if stripped.endswith("/v1") else f"{stripped}/v1"


async def probe(url: str, api_key: str = "", transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """``{"available", "message"}``: whether the OpenAI-compatible service at ``url`` answers ``GET /models``.

    Any answer short of a server error means the service is reachable; 401 / 403 mean the key is wrong.
    Asked from this service's own network, which is where parsing calls it from.
    """

    if not url:
        return {"available": False, "message": "没有可用的服务地址"}
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    target = f"{openai_base(url)}/models"
    last_exc: httpx.HTTPError | None = None
    response: httpx.Response | None = None
    for attempt in range(max(1, PROBE_ATTEMPTS)):
        try:
            async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=PROBE_TIMEOUT_S) as client:
                response = await client.get(target, headers=headers)
            break
        except _TRANSIENT_ERRORS as exc:
            last_exc = exc
            if attempt + 1 < PROBE_ATTEMPTS:
                await asyncio.sleep(PROBE_RETRY_DELAY_S)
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
    """A plain red ``size`` × ``size`` PNG as a data URL (vision models refuse images under about 10 px)."""

    rows = b"".join(b"\x00" + b"\xff\x00\x00" * size for _ in range(size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def omni_audio(model: str) -> bool:
    """Omni multimodal models (e.g. Qwen3-Omni) that accept ``input_audio`` on chat completions."""

    return "omni" in model.lower()


def qwen_audio(model: str) -> bool:
    """Models the DA platform transcribes through chat completions instead of ``/audio/transcriptions``."""

    name = model.lower()
    return omni_audio(model) or any(tag in name for tag in ("qwen-audio", "qwen2-audio", "qwen_audio"))


def _refusal(response: httpx.Response) -> str:
    """The service's own reason, short (an OpenAI-style error body, else the start of the text)."""

    try:
        body = response.json()
        error = body.get("error") if isinstance(body, dict) else None
        reason = error.get("message") if isinstance(error, dict) else error if isinstance(error, str) else None
    except ValueError:
        reason = None
    reason = str(reason or response.text or "").strip().replace("\n", " ")
    return reason[:200]


async def check(kind: str, url: str, api_key: str, model: str,
                transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """``{"available", "message"}`` from one real call made the way the DA platform makes it when parsing.

    Speech: a 1 s silence to ``/audio/transcriptions`` (Whisper-compatible), or through chat completions for
    Qwen-Audio models. Video understanding: a small image through chat completions, not streamed. Asked from this
    service's own network; costs one tiny model call.
    """

    if not url:
        return {"available": False, "message": "没有可用的服务地址"}
    if not model:
        return {"available": False, "message": "先填写模型名再测试"}
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    base = openai_base(url)
    if kind == "asr" and not qwen_audio(model):
        what, path = "转写接口 /audio/transcriptions", "/audio/transcriptions"
        request = {"files": {"file": ("probe.wav", silence_wav(), "audio/wav")},
                   "data": {"model": model, "response_format": "verbose_json"}}
    else:
        if kind == "asr":
            audio = base64.b64encode(silence_wav()).decode()
            if omni_audio(model):
                part = {
                    "type": "input_audio",
                    "input_audio": {"data": f"data:audio/wav;base64,{audio}", "format": "wav"},
                }
            else:
                part = {"type": "audio_url", "audio_url": {"url": f"data:audio/wav;base64,{audio}"}}
            prompt = "请将这段音频转录为文字。只输出转录文本。"
        else:
            part = {"type": "image_url", "image_url": {"url": probe_png()}}
            prompt = "图片是什么颜色？只回答颜色。"
        what, path = "对话接口 /chat/completions", "/chat/completions"
        request = {"json": {"model": model, "max_tokens": 64,
                            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, part]}]}}
    target = f"{base}{path}"
    response: httpx.Response | None = None
    last_exc: httpx.HTTPError | None = None
    for attempt in range(max(1, CHECK_ATTEMPTS)):
        try:
            async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=CHECK_TIMEOUT_S) as client:
                response = await client.post(target, headers=headers, **request)
            break
        except _TRANSIENT_ERRORS as exc:
            last_exc = exc
            if attempt + 1 < CHECK_ATTEMPTS:
                await asyncio.sleep(CHECK_RETRY_DELAY_S)
        except httpx.HTTPError as exc:
            return {"available": False, "message": f"连不上：{type(exc).__name__}"}
    if response is None:
        if isinstance(last_exc, httpx.TimeoutException):
            return {"available": False, "message": f"{int(CHECK_TIMEOUT_S)} 秒内没有应答"}
        return {"available": False, "message": f"连不上：{type(last_exc).__name__}"}
    status = response.status_code
    if status == 200:
        return {"available": True, "message": f"已用模型 {model} 实际调用{what}"}
    if status in (401, 403):
        return {"available": False, "message": f"服务拒绝了密钥（HTTP {status}）"}
    if status == 404 and kind == "asr" and path == "/audio/transcriptions":
        return {"available": False,
                "message": "这个服务没有 Whisper 兼容的转写接口 /audio/transcriptions（HTTP 404），请换成提供这个接口的转写服务"}
    reason = _refusal(response)
    return {"available": False, "message": f"{what}调用失败（HTTP {status}）{'：' + reason if reason else ''}"}


def _loopback(host: str) -> bool:
    """An address that, inside a container, is the container itself."""

    name = host.lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False
