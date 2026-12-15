"""Video understanding (contract 9.10): keyframes described by a vision model, the sound track transcribed.

After the DA platform's video processor: a frame every 30 s (at most 120), up to 20 of them evenly spread sent to the
vision model one at a time, consecutive frames whose descriptions share most words merged into one scene, and the
sound track (16 kHz mono) sent to speech to text. The transcript keeps the service's own timestamps (the DA platform
spreads the text by length instead), each line placed in the scene it starts in. The result is Markdown with
``time_start`` / ``time_end`` locators, so a chunk takes the player to its place.

ffmpeg and ffprobe are called with argument lists, never through a shell.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..media_settings import MediaService
from . import ParseError, ParseResult, SourceBlock, service_slot
from .asr_client import Segment, segments_of, time_locator, transcribe_body

FRAME_INTERVAL_S = 30
MAX_FRAMES = 120
MAX_DESCRIBED_FRAMES = 20
FRAME_WIDTH = 320
FFMPEG_TIMEOUT_S = 600.0
# Container formats of the supported uploads, including WebM (Matroska) and WMV (ASF).
VIDEO_DEMUXERS = "mov,avi,matroska,webm,flv,asf"
VLM_TIMEOUT_S = 90.0
# Jaccard overlap of the words of two frame descriptions above which they are one scene (as DA)
SAME_SCENE = 0.35
FRAME_PROMPT = (
    "这是视频的第{index}/{total}帧（时间 {at}）。请详细且如实地描述这个视频帧中看到的所有内容，包括：\n"
    "1. 场景环境（室内/室外、空间布局、背景）\n2. 人物（数量、动作、表情、衣着）\n3. 屏幕上或画面中的任何文字\n"
    "4. 物体、工具、设备\n5. 其他显著特征\n\n重要：只描述你确实看到的内容，不要编造或推测不存在的细节。"
)
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None


@dataclass
class Scene:
    start: float
    end: float
    description: str


async def _run(*args: str, timeout: float = FFMPEG_TIMEOUT_S) -> bytes:
    """Run a program with an argument list (no shell); stdout, or a ParseError with its complaint."""

    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise ParseError("parse_failed", f"视频解析需要 {args[0]}，但当前环境没有安装") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            proc.kill()
        await proc.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise ParseError("parse_failed", f"{args[0]} 在 {timeout:g} 秒内没有处理完这个视频") from exc
    if proc.returncode != 0:
        raise ParseError("parse_failed", f"{args[0]} 处理失败：{err.decode(errors='replace').strip()[-300:]}")
    return out


def mmss(seconds: float) -> str:
    whole = int(max(0, seconds))
    return f"{whole // 60:02d}:{whole % 60:02d}"


async def probe(path: Path) -> tuple[float, str | None, bool]:
    """Duration, video dimensions and presence of an audio track."""

    out = await _run(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", VIDEO_DEMUXERS, "-show_entries",
        "format=duration:stream=codec_type,width,height",
        "-of", "json", "-i", str(path), timeout=30,
    )
    try:
        info = json.loads(out or b"{}")
    except ValueError:
        info = {}
    try:
        duration = float((info.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    streams = info.get("streams") or []
    stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    size = f"{stream['width']}x{stream['height']}" if stream.get("width") and stream.get("height") else None
    return duration, size, any(s.get("codec_type") == "audio" for s in streams)


async def keyframes(path: Path, duration: float, folder: Path) -> list[tuple[float, Path]]:
    """(time, JPEG) of a frame every 30 s, at most 120, scaled to 320 px wide."""

    count = min(max(1, math.ceil(duration / FRAME_INTERVAL_S)), MAX_FRAMES)
    interval = max(FRAME_INTERVAL_S, math.ceil(duration / MAX_FRAMES))
    # Select the first actual frame, including on clips shorter than one frame interval.
    select = f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{interval})',scale={FRAME_WIDTH}:-2"
    await _run(
        "ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-format_whitelist", VIDEO_DEMUXERS,
        "-i", str(path),
        "-map", "0:v:0", "-vf", select,
        "-vsync", "vfr", "-frames:v", str(count), "-q:v", "4", str(folder / "frame_%04d.jpg"),
    )
    frames = sorted(folder.glob("frame_*.jpg"))
    return [(i * interval, frame) for i, frame in enumerate(frames)]


def evenly(items: list, limit: int) -> list:
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / (limit - 1)
    return [items[round(i * step)] for i in range(limit)]


async def describe_image(service: MediaService, image_url: str, prompt: str, max_tokens: int = 0) -> str:
    """What the vision model says about one image (chat completions, not streamed, thinking off as on the platform)."""

    url, key = service.endpoint()
    base = url if url.endswith("/v1") else f"{url}/v1"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    body: dict = {
        "model": service.model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": image_url}}]}],
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if max_tokens:
        body["max_tokens"] = max_tokens
    async with httpx.AsyncClient(transport=_transport, trust_env=False, timeout=VLM_TIMEOUT_S) as client:
        resp = await client.post(f"{base}/chat/completions", json=body, headers=headers)
    if not resp.is_success:
        raise ParseError("parse_failed", f"视频理解模型调用失败（HTTP {resp.status_code}）",
                         retriable=resp.status_code >= 500 or resp.status_code == 429)
    try:
        content = resp.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ParseError("parse_failed", "视频理解模型没有返回有效的画面描述") from exc
    return content.strip()


def _words(text: str) -> set[str]:
    return set(re.findall(r"[\u4e00-\u9fff]{2,}", text)) | {w.lower() for w in re.findall(r"[A-Za-z]{3,}", text)}


def similar(a: str, b: str) -> bool:
    if a.startswith("[") or b.startswith("["):
        return False
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    overlap = len(wa & wb)
    return overlap / (len(wa) + len(wb) - overlap) > SAME_SCENE


def scenes_of(described: list[tuple[float, str]], duration: float) -> list[Scene]:
    """Consecutive similar frame descriptions merged into scenes; a scene runs to the next one (the last to the end)."""

    scenes: list[Scene] = []
    group: list[tuple[float, str]] = []
    for at, text in described:
        if group and not similar(group[-1][1], text):
            scenes.append(Scene(group[0][0], at, max((t for _, t in group), key=len)))
            group = []
        group.append((at, text))
    if group:
        scenes.append(Scene(group[0][0], max(duration, group[-1][0]), max((t for _, t in group), key=len)))
    return scenes


async def describe_scenes(path: Path, duration: float, folder: Path, service: MediaService) -> list[Scene]:
    frames = evenly(await keyframes(path, duration, folder), MAX_DESCRIBED_FRAMES)
    described: list[tuple[float, str]] = []
    async with service_slot("vlm", 1, FFMPEG_TIMEOUT_S):
        for index, (at, frame) in enumerate(frames, 1):
            image = "data:image/jpeg;base64," + base64.b64encode(frame.read_bytes()).decode()
            prompt = FRAME_PROMPT.format(index=index, total=len(frames), at=mmss(at))
            try:
                text = await describe_image(service, image, prompt)
            except (httpx.HTTPError, ParseError) as exc:
                # one frame that fails is noted, as on the platform; the video still gets the others
                text = f"[帧分析失败：{getattr(exc, 'message', type(exc).__name__)}]"
            if text:
                described.append((at, text))
    if described and all(t.startswith("[帧分析失败") for _, t in described):
        raise ParseError("parse_failed", f"视频理解模型没能描述任何画面：{described[0][1]}", retriable=True)
    return scenes_of(described, duration)


async def transcript(path: Path, folder: Path, service: MediaService) -> list[Segment]:
    """The sound track (16 kHz mono WAV) transcribed; empty for a video without sound."""

    wav = folder / "audio.wav"
    await _run("ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-format_whitelist", VIDEO_DEMUXERS,
               "-i", str(path), "-map", "0:a:0", "-vn",
               "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(wav), "-y")
    if not wav.exists() or wav.stat().st_size <= 44:
        return []
    return segments_of(await transcribe_body("audio.wav", wav.read_bytes(), service))


def video_markdown(name: str, duration: float, size: str | None, scenes: list[Scene],
                   lines: list[Segment]) -> tuple[str, list[SourceBlock]]:
    """The video as Markdown: a section per scene with the transcript lines that start in it, each tied to its time."""

    parts: list[str] = []
    blocks: list[SourceBlock] = []
    length = 0

    def add(text: str, locator: dict | None = None) -> None:
        nonlocal length
        if parts:
            length += 2  # the blank line between paragraphs
        if locator:
            blocks.append(SourceBlock(length, length + len(text), locator))
        parts.append(text)
        length += len(text)

    add(f"# 视频：{name}")
    add("时长 " + mmss(duration) + (f"，分辨率 {size}" if size else ""))

    def dialog(segments: list[Segment]) -> None:
        for s in segments:
            at = f"[{mmss(s.start)}] " if s.start is not None else ""
            add(f"{at}{s.text}", time_locator("video", s.start, s.end) if s.start is not None else None)

    # each line goes to the scene it starts in (a scene lasts until the next one starts); untimed lines, and lines
    # before the first scene, go to a section of their own
    assigned: list[list[Segment]] = [[] for _ in scenes]
    rest: list[Segment] = []
    for line in lines:
        found = None
        if line.start is not None:
            for i, scene in enumerate(scenes):
                following = scenes[i + 1].start if i + 1 < len(scenes) else math.inf
                if scene.start <= line.start < following:
                    found = i
        (assigned[found] if found is not None else rest).append(line)
    for i, scene in enumerate(scenes):
        add(f"## 场景{i + 1}（{mmss(scene.start)}-{mmss(scene.end)}）\n\n{scene.description}",
            time_locator("video", scene.start, scene.end))
        if assigned[i]:
            add("### 对话")
            dialog(assigned[i])
    if rest:
        add("## 转写")
        dialog(rest)
    return "\n\n".join(parts), blocks


async def read_video(file_name: str, data: bytes, video: MediaService | None, asr: MediaService | None) -> ParseResult:
    """Describe a video with whichever of the two services is on; at least one has to be."""

    use_vision = video is not None and video.usable
    use_speech = asr is not None and asr.usable
    if not (use_vision or use_speech):
        raise ParseError("unsupported_type", "视频要先在「解析组件」里开启语音转写或视频理解")
    for program in ("ffmpeg", "ffprobe"):
        if shutil.which(program) is None:
            raise ParseError("parse_failed", f"视频解析需要 {program}，但当前环境没有安装")
    with tempfile.TemporaryDirectory(prefix="kbs-video-") as tmp:
        folder = Path(tmp)
        path = folder / ("input" + Path(file_name).suffix.lower())
        path.write_bytes(data)
        duration, size, has_audio = await probe(path)
        scenes = await describe_scenes(path, duration, folder, video) if use_vision and size else []
        lines = await transcript(path, folder, asr) if use_speech and has_audio else []
    if not scenes and not lines:
        raise ParseError("empty_content", "视频没有得到画面描述，也没有转写出文字（可能没有画面变化和声音）")
    markdown, blocks = video_markdown(Path(file_name).name, duration, size, scenes, lines)
    metadata: dict = {"duration_s": round(duration, 3), "scenes": len(scenes), "transcript_lines": len(lines)}
    if size:
        metadata["resolution"] = size
    if use_vision:
        metadata["vision_model"] = video.model
    if use_speech:
        metadata["asr_model"] = asr.model
    return ParseResult(markdown=markdown, engine="video", source_blocks=blocks, metadata=metadata)
