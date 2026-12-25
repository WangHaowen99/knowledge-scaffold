from __future__ import annotations

import asyncio
import os
import shutil
import signal
import tempfile
from contextlib import suppress
from pathlib import Path

from kb_provider_kit import ProviderError
from kb_provider_kit.parsing import service_slot

LEGACY = {"doc": "docx", "ppt": "pptx"}
FORMATS = frozenset((*LEGACY, *LEGACY.values()))
CONVERSION_TIMEOUT = 120


def available_types() -> set[str]:
    return set(FORMATS) if shutil.which("libreoffice") else set(LEGACY.values())


async def convert(name: str, data: bytes) -> tuple[str, bytes]:
    source_type = Path(name).suffix[1:].lower()
    target_type = LEGACY[source_type]
    executable = shutil.which("libreoffice")
    if not executable:
        raise ProviderError(422, "converter_unavailable", "当前服务缺少 LibreOffice，请先将文件另存为 DOCX 或 PPTX")
    if not data:
        raise ProviderError(422, "conversion_failed", "Office 文件为空，请检查文件后重试")
    async with service_slot("office", 1, CONVERSION_TIMEOUT):
        with tempfile.TemporaryDirectory(prefix="office-") as folder:
            work = Path(folder)
            source = work / f"source.{source_type}"
            target = work / f"source.{target_type}"
            await asyncio.to_thread(source.write_bytes, data)
            process = await asyncio.create_subprocess_exec(
                executable, "--headless", "--norestore", "--nofirststartwizard",
                f"-env:UserInstallation={(work / 'profile').as_uri()}",
                "--convert-to", target_type, "--outdir", folder, str(source),
                cwd=folder, env={"HOME": folder, "TMPDIR": folder, "PATH": os.defpath, "LANG": "C.UTF-8"},
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
            )
            try:
                await asyncio.wait_for(process.wait(), CONVERSION_TIMEOUT)
            except (TimeoutError, asyncio.CancelledError) as exc:
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise ProviderError(504, "conversion_timeout", "Office 文件转换超时，请另存为 DOCX 或 PPTX 后重试") from exc
            if process.returncode or not target.is_file() or not target.stat().st_size:
                raise ProviderError(422, "conversion_failed", "Office 文件转换失败，请检查文件或另存为 DOCX 或 PPTX")
            return str(Path(name).with_suffix(f".{target_type}")), await asyncio.to_thread(target.read_bytes)
