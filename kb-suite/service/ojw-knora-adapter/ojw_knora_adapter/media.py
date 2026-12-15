"""MinerU, speech-to-text, video understanding, and scanned-PDF OCR for OJW-Knora.

OJW-Knora parses text-layer PDFs and Office/text files natively, but has no MinerU, ASR or VLM
integration (and returns ``OCR_REQUIRED`` on scanned PDFs). This module keeps the deployment's
MinerU and media settings handed over by kb-gateway in the adapter's state directory, parses
images, audio, video and scanned PDFs into Markdown, and stores the original files under the
OJW document id for preview and download.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import shutil
import tempfile
import time
from io import BytesIO
from pathlib import Path

import httpx

from kb_provider_kit import ProviderError
from kb_provider_kit import mineru as kit
from kb_provider_kit import media_check, media_settings, mineru_settings
from kb_provider_kit.job_control import Defer
from kb_provider_kit.media_settings import MediaService
from kb_provider_kit.parsing import AUDIO_TYPES, MINERU_IMAGE_TYPES, VIDEO_TYPES, ParseError, ParseResult
from kb_provider_kit.parsing import asr_client, mineru_client, video_client

from .client import get_settings

logger = logging.getLogger(__name__)

TRANSCRIPT_SUFFIX = ".transcript.md"
ORIGINALS_DIR = "media-originals"
MINERU_FILE = "mineru.json"
STATE_TTL_S = 5.0
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None


def file_type(name: str) -> str:
    return Path(name).suffix.lower().lstrip(".")


def is_media(name: str) -> bool:
    return file_type(name) in MINERU_IMAGE_TYPES | AUDIO_TYPES | VIDEO_TYPES


def pdf_needs_ocr(data: bytes) -> bool:
    """True when a PDF has at least one non-blank page with no extractable text (what OJW fails with OCR_REQUIRED)."""

    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(data), strict=True)
    except Exception:  # noqa: BLE001 - let OJW validate malformed/encrypted PDFs itself
        return False
    if reader.is_encrypted or not reader.pages:
        return False
    for page in reader.pages:
        try:
            text = page.extract_text()
        except Exception:  # noqa: BLE001
            return False
        if text and text.strip():
            continue
        try:
            contents = page.get_contents()
            if contents is not None and contents.get_data().strip():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


class Mineru:
    """The deployment's MinerU setting (contract 9.9), kept in the adapter's state directory."""

    def __init__(self, state_dir: str) -> None:
        self.path = Path(state_dir) / MINERU_FILE
        self.publish()

    def publish(self) -> None:
        target = os.getenv("OJW_MINERU_CONFIG")
        if target:
            from .resumable import atomic

            atomic(Path(target), self.effective()[0])

    def _load(self) -> dict | None:
        try:
            return kit.check_setting(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, ProviderError) as exc:
            logger.error("saved MinerU setting unreadable (%s): %s", self.path, exc)
            return None

    def _save(self, setting: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as partial:
            temp_path = Path(partial.name)
        try:
            temp_path.write_text(json.dumps(setting, ensure_ascii=False), encoding="utf-8")
            os.replace(temp_path, self.path)
        finally:
            temp_path.unlink(missing_ok=True)

    def effective(self) -> tuple[dict, str]:
        saved = self._load()
        if saved is not None:
            return saved, "settings"
        s = get_settings()
        mode = s.mineru_mode if s.mineru_mode in kit.MODES else kit.mode_of(s.mineru_mode)
        try:
            url = kit.check_url(s.mineru_url)
        except ProviderError:
            url = ""
        return {"enabled": bool(s.mineru_enabled and url), "api_url": url, "mode": mode}, "deployment"

    def current(self) -> mineru_settings.Mineru:
        setting, _ = self.effective()
        return mineru_settings.from_saved(setting)

    def image_types(self) -> list[str]:
        return sorted(MINERU_IMAGE_TYPES) if self.effective()[0]["enabled"] else []

    async def view(self) -> dict:
        setting, source = self.effective()
        if not setting["enabled"]:
            status = {"available": False, "version": None, "message": "未开启"}
        else:
            status = await kit.probe(setting["api_url"], _transport)
        return kit.view(setting, source, status)

    async def take(self, setting: dict) -> dict:
        self._save(setting)
        self.publish()
        return await self.view()

    async def test(self, url: str) -> dict:
        return await kit.probe(url, _transport)


class Media:
    """Speech-to-text, video understanding, and local original storage for media and OCR-rescued PDFs."""

    def __init__(self, state_dir: str) -> None:
        self.root = Path(state_dir)
        self._saved: dict[str, tuple[float, MediaService]] = {}

    def _read(self, path: Path) -> dict | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ProviderError(500, "settings_unavailable", "读取已保存的解析组件设置失败") from exc
        return value

    def current(self, kind: str) -> MediaService:
        now = time.monotonic()
        cached = self._saved.get(kind)
        if cached is not None and now - cached[0] < STATE_TTL_S:
            return cached[1]
        saved = self._read(self.root / f"media-{kind}.json")
        if isinstance(saved, dict):
            service = media_settings.from_saved(kind, saved)
        else:
            service = media_settings.from_deployment(kind)
        self._saved[kind] = (now, service)
        return service

    async def view(self, kind: str) -> dict:
        return await media_settings.view(self.current(kind))

    async def take(self, kind: str, body: object) -> dict:
        try:
            setting = media_settings.check_setting(kind, body)
        except media_settings.SettingError as exc:
            raise ProviderError(400, "bad_request", str(exc)) from exc
        self._saved.pop(kind, None)
        if setting["api_key"] == media_settings.MASK:
            setting["api_key"] = self.current(kind).api_key
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as partial:
            temp_path = Path(partial.name)
        try:
            temp_path.write_text(json.dumps(setting, ensure_ascii=False), encoding="utf-8")
            os.replace(temp_path, self.root / f"media-{kind}.json")
        finally:
            temp_path.unlink(missing_ok=True)
        self._saved.pop(kind, None)
        return await self.view(kind)

    async def test(self, kind: str, url: str, api_key: str, model: str) -> dict:
        if api_key == media_settings.MASK:
            api_key = self.current(kind).api_key
        return await media_check.check(MediaService(kind, True, url, model, api_key, "settings"))

    def file_types(self) -> list[str]:
        asr, video = self.current("asr").usable, self.current("video").usable
        return sorted(AUDIO_TYPES if asr else set()) + sorted(VIDEO_TYPES if asr or video else set())

    async def markdown(self, name: str, data: bytes, mineru: mineru_settings.Mineru | None = None) -> str:
        ext = file_type(name)
        try:
            if ext in MINERU_IMAGE_TYPES:
                if mineru is None or not mineru.enabled:
                    raise ParseError("unsupported_without_ocr", "图片要先在「解析组件」里开启 MinerU")
                result = await mineru_client.read_image(name, data, mineru)
                return f"# 图片：{name}\n\n{result.markdown}"
            asr = self.current("asr")
            if ext in AUDIO_TYPES:
                if not asr.usable:
                    raise ParseError("unsupported_type", "音频要先在「解析组件」里开启语音转写")
                result = await asr_client.transcribe(name, data, asr)
                starts = {b.start: video_client.mmss(b.locator["time_start"]) for b in result.source_blocks}
                lines = []
                offset = 0
                for line in result.markdown.splitlines(keepends=True):
                    lines.append(f"[{starts[offset]}] {line}" if offset in starts else line)
                    offset += len(line)
                return f"# 音频：{name}\n\n{''.join(lines)}"
            result = await video_client.read_video(name, data, self.current("video"), asr)
            return result.markdown
        except Defer as exc:
            raise ProviderError(503, "parser_busy", "解析服务繁忙，请稍后重试") from exc
        except ParseError as exc:
            if exc.code in ("unsupported_type", "unsupported_without_ocr"):
                raise ProviderError(415, exc.code, exc.message) from exc
            status = 502 if exc.retriable else 400
            raise ProviderError(status, exc.code, exc.message) from exc

    async def ocr_pdf(self, name: str, data: bytes, mineru: mineru_settings.Mineru) -> str:
        """Read a scanned PDF with MinerU and return Markdown."""

        try:
            empty = ParseResult(markdown="", engine="ojw", metadata={"page_count": 1})
            result = await mineru_client.rescue_scanned(name, data, empty, mineru)
        except Defer as exc:
            raise ProviderError(503, "parser_busy", "解析服务繁忙，请稍后重试") from exc
        except ParseError as exc:
            status = 502 if exc.retriable else 400
            raise ProviderError(status, exc.code, exc.message) from exc
        if not result.markdown.strip():
            raise ProviderError(400, "empty_content", "MinerU 没有在 PDF 扫描件中识别出文字")
        return result.markdown

    def _dir(self, raw_doc: str) -> Path:
        invalid_chars = "/" in raw_doc or "\\" in raw_doc
        if not raw_doc or invalid_chars or raw_doc in (".", ".."):
            raise ProviderError(400, "bad_request", "文档 ID 不合法")
        return self.root / ORIGINALS_DIR / raw_doc

    def stage(self, raw_kb: str, name: str, data: bytes) -> Path:
        base = self.root / ORIGINALS_DIR
        base.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix=".upload-", dir=base))
        try:
            (folder / "file").write_bytes(data)
            meta = {"kb": raw_kb, "name": name, "file_type": file_type(name), "size": len(data),
                    "content_type": mimetypes.guess_type(name)[0] or "application/octet-stream"}
            (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            return folder
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def keep(self, staged: Path, raw_doc: str) -> None:
        target = self._dir(raw_doc)
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        staged.rename(target)

    def original(self, raw_doc: str) -> tuple[Path, dict] | None:
        try:
            folder = self._dir(raw_doc)
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, ProviderError):
            return None
        path = folder / "file"
        return (path, meta) if isinstance(meta, dict) and path.is_file() else None

    def drop(self, raw_docs: list[str]) -> None:
        for raw_doc in raw_docs:
            try:
                shutil.rmtree(self._dir(raw_doc), ignore_errors=True)
            except ProviderError:
                continue

    def drop_kb(self, raw_kb: str) -> None:
        base = self.root / ORIGINALS_DIR
        if not base.exists():
            return
        for folder in base.iterdir():
            if folder.name.startswith(".upload-"):
                continue
            try:
                meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("kb") == raw_kb:
                shutil.rmtree(folder, ignore_errors=True)

    def overlay(self, view: dict, raw_doc: str) -> dict:
        """Show a media or OCR-rescued PDF under its original name, type and size, not the transcript's."""

        found = self.original(raw_doc)
        if found is None:
            return view
        _, meta = found
        title = view.get("title") or ""
        if not title or title.endswith(TRANSCRIPT_SUFFIX):
            title = meta["name"]
        return {**view, "title": title, "file_name": meta["name"], "file_type": meta["file_type"],
                "file_size": meta["size"]}
