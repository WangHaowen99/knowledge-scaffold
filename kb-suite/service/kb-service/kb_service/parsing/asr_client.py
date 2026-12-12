"""Speech to text for audio files and the sound track of videos (contract 9.10; KBS_ASR_* until a setting is saved).

Uses the Whisper transcription endpoint or the Qwen-Audio chat endpoint selected by the model name.
Segments of a ``verbose_json`` answer become one line each,
tied to their time range (``time_start`` / ``time_end`` in seconds, as the contract's locators); a plain
``{"text": ...}`` answer is kept as is.
"""

from __future__ import annotations

import base64
import mimetypes
from dataclasses import dataclass

import httpx

from ..config import get_settings
from ..media_settings import MediaService
from . import ParseError, ParseResult, SourceBlock, service_slot

_CONNECT_TIMEOUT_S = 15.0
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None


@dataclass
class Segment:
    start: float | None
    end: float | None
    text: str


def transcription_url(service: MediaService) -> str:
    """The endpoint to post to. A page setting names an OpenAI base (``/v1`` added as the DA platform does);
    KBS_ASR_API_URL is taken as it always was (the base or the endpoint itself)."""

    url, _ = service.endpoint()
    if not url:
        return ""
    if uses_audio_chat(service):
        path = "/chat/completions"
    else:
        path = "/audio/transcriptions"
    if url.endswith(path):
        return url
    if service.source == "settings" and not url.endswith("/v1"):
        url += "/v1"
    return f"{url}{path}"


def uses_omni_audio(service: MediaService) -> bool:
    """Omni multimodal models (e.g. Qwen3-Omni) take ``input_audio`` on ``/chat/completions``."""

    return "omni" in service.model.lower()


def uses_audio_chat(service: MediaService) -> bool:
    name = service.model.lower()
    return uses_omni_audio(service) or any(tag in name for tag in ("qwen-audio", "qwen2-audio", "qwen_audio"))


def _audio_chat_part(file_name: str, data: bytes, service: MediaService) -> dict:
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else "wav"
    mime = "audio/wav" if ext == "wav" else mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    audio = base64.b64encode(data).decode("ascii")
    if uses_omni_audio(service):
        audio_format = ext if ext in ("wav", "mp3", "flac", "ogg", "m4a", "aac", "pcm") else "wav"
        return {"type": "input_audio", "input_audio": {"data": f"data:{mime};base64,{audio}", "format": audio_format}}
    return {"type": "audio_url", "audio_url": {"url": f"data:{mime};base64,{audio}"}}


async def transcribe_body(file_name: str, data: bytes, service: MediaService) -> dict:
    """The service's answer to one transcription request (``verbose_json``), or a ParseError saying why not."""

    settings = get_settings()
    url = transcription_url(service)
    if not url:
        where = "KBS_ASR_API_URL" if service.source == "deployment" else "「解析组件 → 语音转写」里的服务地址"
        raise ParseError("asr_error", f"已开启语音转写，但没有配置地址 {where}")
    _, key = service.endpoint()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    timeout = httpx.Timeout(settings.asr_timeout_s, connect=_CONNECT_TIMEOUT_S)
    async with service_slot("asr", settings.asr_concurrency, settings.asr_timeout_s):
        try:
            async with httpx.AsyncClient(transport=_transport, trust_env=False, timeout=timeout) as client:
                if uses_audio_chat(service):
                    parts = [{"type": "text", "text": "请将这段音频转录为文字。只输出转录文本。"},
                             _audio_chat_part(file_name, data, service)]
                    body = {"model": service.model, "messages": [{"role": "user", "content": parts}]}
                    resp = await client.post(url, json=body, headers=headers)
                else:
                    form = {"model": service.model, "response_format": "verbose_json"}
                    resp = await client.post(url, data=form, files={"file": (file_name, data)}, headers=headers)
        except httpx.TimeoutException as exc:
            raise ParseError(
                "asr_error", f"语音转写在 {settings.asr_timeout_s:g} 秒内没有完成（KBS_ASR_TIMEOUT_S），录音较长时可调大后重新解析"
            ) from exc
        except httpx.HTTPError as exc:
            raise ParseError("asr_error", f"连不上语音转写服务（{type(exc).__name__}），稍后会重试", retriable=True) from exc
    if not resp.is_success:
        retriable = resp.status_code >= 500 or resp.status_code == 429
        detail = resp.text.strip()[:300]
        raise ParseError(
            "asr_error" if retriable else "parse_failed",
            f"语音转写失败（HTTP {resp.status_code}{'：' + detail if detail else ''}）",
            retriable=retriable,
        )
    try:
        body = resp.json()
        if uses_audio_chat(service):
            body = {"text": body["choices"][0]["message"]["content"]}
        if not isinstance(body, dict) or not ("segments" in body or isinstance(body.get("text"), str)):
            raise ValueError
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise ParseError("parse_failed", "语音转写服务没有返回有效的转写结果") from exc
    return body


def segments_of(body: dict) -> list[Segment]:
    """Timed segments of a transcription; the whole text as one untimed segment when there are none."""

    found = []
    for item in body.get("segments") if isinstance(body.get("segments"), list) else []:
        text = str(item.get("text") or "").strip() if isinstance(item, dict) else ""
        if not text:
            continue
        start, end = item.get("start"), item.get("end")
        timed = isinstance(start, (int, float)) and isinstance(end, (int, float))
        found.append(Segment(float(start) if timed else None, float(end) if timed else None, text))
    if not found:
        text = str(body.get("text") or "").strip()
        if text:
            found.append(Segment(None, None, text))
    return found


def time_locator(kind: str, start: float | None, end: float | None) -> dict:
    locator: dict = {"type": kind}
    if start is not None and end is not None:
        locator.update(time_start=round(start, 3), time_end=round(end, 3))
    return locator


async def transcribe(file_name: str, data: bytes, service: MediaService | None = None) -> ParseResult:
    from ..media_settings import current

    service = service or await current("asr")
    body = await transcribe_body(file_name, data, service)
    lines: list[str] = []
    blocks: list[SourceBlock] = []
    offset = 0
    for segment in segments_of(body):
        if lines:
            offset += 1
        if segment.start is not None:
            blocks.append(SourceBlock(offset, offset + len(segment.text), time_locator("audio", segment.start, segment.end)))
        lines.append(segment.text)
        offset += len(segment.text)
    markdown = "\n".join(lines)
    if not markdown:
        raise ParseError("empty_content", "语音转写没有得到文字（录音可能是静音或纯音乐）")
    metadata = {"asr_model": service.model}
    language = body.get("language")
    if isinstance(language, str):
        metadata["language"] = language
    return ParseResult(markdown=markdown, engine="asr", source_blocks=blocks, metadata=metadata)
