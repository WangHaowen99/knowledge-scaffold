"""Private local media parser used only by the OJW ingestion workers."""
import asyncio
import json
import os
import tempfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from kb_provider_kit.parsing import AUDIO_TYPES, MINERU_IMAGE_TYPES, VIDEO_TYPES, ParseError
from kb_provider_kit.parsing import asr_client, mineru_client, video_client


async def speech(source, folder, service, video=False):
    demuxers = video_client.VIDEO_DEMUXERS if video else "wav,mp3,flac,aac,ogg,mov,asf"
    await video_client._run(
        "ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-format_whitelist", demuxers,
        "-i", str(source), "-map", "0:a:0", "-vn", "-t", "43201", "-ar", "16000", "-ac", "1",
        "-acodec", "pcm_s16le", "-f", "segment", "-segment_time", "300", str(folder / "audio-%04d.wav"),
    )
    lines = []
    for index, part in enumerate(sorted(folder.glob("audio-*.wav"))):
        if index >= 144:
            raise ValueError("media duration")
        data = await asyncio.to_thread(part.read_bytes)
        part.unlink()
        if len(data) <= 44:
            continue
        for row in asr_client.segments_of(await asr_client.transcribe_body(part.name, data, service)):
            start = index * 300 + (row.start or 0)
            end = index * 300 + row.end if row.end is not None else None
            lines.append(asr_client.Segment(start, end, row.text))
    return lines


async def transcribe(name, source, media, mineru):
    kind = Path(name).suffix.lower().lstrip(".")
    if kind in MINERU_IMAGE_TYPES:
        config = mineru.current()
        if not config.enabled:
            raise ValueError("disabled")
        with source.open("rb") as stream:
            result = await mineru_client.read_image(name, stream, config)
        return result.markdown
    asr = media.current("asr")
    if kind in AUDIO_TYPES and asr.usable:
        lines = await speech(source, source.parent, asr)
        return "\n".join(f"[{video_client.mmss(row.start)}] {row.text}" for row in lines)
    if kind in VIDEO_TYPES:
        video = media.current("video")
        duration, size, has_audio = await video_client.probe(source)
        if duration > 43200:
            raise ValueError("media duration")
        scenes = await video_client.describe_scenes(source, duration, source.parent, video) if video.usable and size else []
        lines = await speech(source, source.parent, asr, True) if has_audio and asr.usable else []
        if scenes or lines:
            return video_client.video_markdown(name, duration, size, scenes, lines)[0]
    raise ValueError("no transcript")


@asynccontextmanager
async def media_server(media, mineru):
    address = os.getenv("OJW_MEDIA_SOCKET")
    if not address:
        yield
        return
    socket = Path(address)
    if socket.is_socket():
        socket.unlink()
    slots = asyncio.Semaphore(3)

    async def handle(reader, writer):
        try:
            async with slots, asyncio.timeout(3600):
                header = json.loads(await reader.readline())
                name, remaining = Path(header["name"]).name, int(header["size"])
                if not 0 < remaining <= 500 * 1024**2:
                    raise ValueError("size")
                with tempfile.TemporaryDirectory(prefix="ojw-media-") as tmp:
                    source = Path(tmp) / ("input" + Path(name).suffix.lower())
                    with source.open("wb") as stream:
                        while remaining:
                            part = await reader.readexactly(min(remaining, 1024**2))
                            await asyncio.to_thread(stream.write, part)
                            remaining -= len(part)
                    text = await transcribe(name, source, media, mineru)
                    if not text.strip() or len(text) > 2_000_000:
                        raise ValueError("empty or oversized")
                    writer.write(json.dumps({"text": text}, ensure_ascii=False).encode())
                    await writer.drain()
        except (ValueError, KeyError, OSError, ParseError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_unix_server(handle, path=socket)
    socket.chmod(0o600)
    try:
        async with server:
            yield
    finally:
        socket.unlink(missing_ok=True)
