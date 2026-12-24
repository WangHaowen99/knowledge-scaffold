from __future__ import annotations

import json
from pathlib import Path

import httpx
from kb_provider_kit import ProviderError, media, media_settings, mineru, mineru_settings
from kb_provider_kit.job_control import Defer
from kb_provider_kit.parsing import ParseError, asr_client, mineru_client, video_client

from . import office

IMAGE_TYPES = {"png", "jpg", "jpeg", "webp", "bmp", "tiff"}


def mineru_file_types() -> list[str]:
    return sorted({"pdf"} | IMAGE_TYPES | office.available_types())


async def _parse_mineru(name, data, setting, ext):
    parser = mineru.check_setting(setting)
    if ext in office.FORMATS:
        parser["mode"] = "pipeline"
    if ext in office.LEGACY:
        name, data = await office.convert(name, data)
    return await mineru_client.parse_document(name, data, mineru_settings.from_saved(parser), with_pages=ext == "pdf")


async def parse_upload(name, content, raw):
    if not raw:
        return None
    config = json.loads(raw)
    options = config.get("options", {})
    ext = Path(name).suffix[1:].lower()
    document = ext in office.FORMATS or (ext == "pdf" and options.get("parse_pdf", True))
    image = ext in IMAGE_TYPES and options.get("parse_images", True)
    audio = ext in {"mp3", "wav", "flac", "m4a", "ogg"}
    video = ext in {"mp4", "mov", "mkv", "webm"}
    services = {kind: media_settings.from_saved(kind, media.check_setting(kind, config[kind]))
                for kind in ("video", "asr") if config.get(kind, {}).get("enabled") and config[kind].get("api_url")}
    voice = services.get("asr") if not video or options.get("video_audio", True) else None
    vision = services.get("video")
    use_mineru = (document or image) and config.get("mineru", {}).get("enabled")
    if not (use_mineru or audio and voice or video and (voice or vision)):
        return None
    data = content if isinstance(content, bytes) else content.read()
    try:
        if use_mineru:
            result = await _parse_mineru(name, data, config["mineru"], ext)
        elif audio:
            result = await asr_client.transcribe(name, data, voice)
        else:
            result = await video_client.read_video(name, data, vision, voice)
    except (ParseError, Defer, httpx.HTTPError, OSError) as error:
        raise ProviderError(502, "parse_failed", "个人解析服务处理失败，请检查服务地址和模型配置") from error
    if not result.markdown.strip():
        raise ProviderError(422, "empty_content", "个人解析服务未提取出正文")
    return name + ".md", result.markdown.encode("utf-8"), "text/markdown"
