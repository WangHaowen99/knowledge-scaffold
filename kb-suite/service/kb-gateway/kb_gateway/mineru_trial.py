"""Whether the configured MinerU can parse in a mode (contract 9.9): one synthetic page, parsed for real.

mineru-api 3.x reports no capabilities: its ``/health`` says nothing about models or accelerators. So
kb-gateway submits a one-page synthetic PDF with the mode's backend and reads the outcome. A task that
fails names what is missing (the VLM weights for hybrid and vlm, typically); a page that takes long
means the mode runs without GPU / NPU. mineru-api cannot cancel a task: one still running when the wait
ends finishes on its own, which is why results are kept for a while per address and mode.
"""

from __future__ import annotations

import asyncio
import re
import time

import httpx

BACKENDS = {"pipeline": "pipeline", "hybrid": "hybrid-auto-engine", "vlm": "vlm-auto-engine"}
LABELS = {"pipeline": "Pipeline", "hybrid": "Hybrid", "vlm": "VLM"}
# the whole trial, submit to result; a cold MinerU loads its models on the first task
WAIT_S = 90.0
# one short page taking longer than this: the mode runs without an accelerator
SLOW_S = 40.0
POLL_S = 2.0
REQUEST_TIMEOUT_S = 15.0
KEEP_S = 600.0
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None
_results: dict[tuple[str, str], tuple[float, dict]] = {}
_MISSING_MODEL = re.compile(
    r"repo id must be in the form|no such file or directory|does not appear to have a file|not a local folder"
    r"|can't load the configuration|models?-dir|model path|safetensors", re.IGNORECASE)
_ACCELERATOR = re.compile(r"cuda|vllm|lmdeploy|npu|gpu", re.IGNORECASE)


def mini_pdf(text: str = "MinerU mode check") -> bytes:
    """A valid one-page PDF with one line of Helvetica text (synthetic)."""

    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def explain(mode: str, error: str) -> str:
    """Why MinerU could not parse in this mode, from the task's error."""

    label = LABELS[mode]
    if mode != "pipeline" and _MISSING_MODEL.search(error):
        return (f"这台 MinerU 没有 {label} 需要的视觉大模型权重（MinerU2.5）：部署 MinerU 时下载全部模型"
                "（mineru-models-download -m all），或把权重目录挂进容器并写进 mineru.json")
    if _MISSING_MODEL.search(error):
        return "这台 MinerU 没有 Pipeline 需要的模型权重（PDF-Extract-Kit）：部署 MinerU 时下载模型，或把权重目录挂进容器"
    if mode != "pipeline" and _ACCELERATOR.search(error):
        return f"这台 MinerU 跑不了 {label}：需要 GPU / NPU 和对应的推理库（vllm / vllm-ascend）。MinerU 的报错：{error[:160]}"
    return f"这台 MinerU 解析失败（{label}）：{error[:200]}"


def _result(mode: str, supported: bool | None, *, seconds: float | None = None, message: str | None = None,
            slow: bool = False) -> dict:
    return {"mode": mode, "supported": supported, "slow": slow, "seconds": None if seconds is None else round(seconds, 1),
            "message": message, "checked_at": int(time.time())}


def kept(url: str, mode: str) -> dict | None:
    """A result for this address and mode from the last ``KEEP_S`` seconds."""

    found = _results.get((url, mode))
    return found[1] if found and time.monotonic() - found[0] < KEEP_S else None


async def trial(url: str, mode: str, *, fresh: bool = False) -> dict:
    """``{mode, supported, slow, seconds, message, checked_at}``: supported is None when the page did not finish in time."""

    found = None if fresh else kept(url, mode)
    if found is not None:
        return found
    result = await _run(url, mode)
    _results[(url, mode)] = (time.monotonic(), result)
    return result


async def _run(url: str, mode: str) -> dict:
    started = time.monotonic()
    form = {"backend": BACKENDS[mode], "return_md": "true", "lang_list": "ch"}
    files = {"files": ("mode-check.pdf", mini_pdf(), "application/pdf")}
    async with httpx.AsyncClient(base_url=url, transport=_transport, trust_env=False, timeout=REQUEST_TIMEOUT_S) as client:
        try:
            response = await client.post("/tasks", data=form, files=files)
        except httpx.HTTPError as exc:
            return _result(mode, False, message=f"连不上 MinerU：{type(exc).__name__}")
        if response.status_code == 404:
            return _result(mode, False, message="这台 MinerU 没有 3.x 的任务接口（/tasks），只支持 mineru-api 3.x")
        task_id = _field(response, "task_id")
        if response.status_code >= 400 or not task_id:
            return _result(mode, False, message=f"MinerU 没有接受试解析：HTTP {response.status_code} {response.text[:160]}")
        while time.monotonic() - started < WAIT_S:
            await asyncio.sleep(POLL_S)
            try:
                status = await client.get(f"/tasks/{task_id}")
            except httpx.HTTPError:
                continue
            state = str(_field(status, "status") or "").lower()
            if state in ("completed", "success", "done"):
                seconds = time.monotonic() - started
                slow = mode != "pipeline" and seconds > SLOW_S
                note = (f"能用，但 1 页用了 {seconds:.0f} 秒，多半没有 GPU / NPU 加速，文档多时建议用 Pipeline"
                        if slow else None)
                return _result(mode, True, seconds=seconds, slow=slow, message=note)
            if state in ("failed", "error"):
                return _result(mode, False, seconds=time.monotonic() - started,
                               message=explain(mode, str(_field(status, "error") or "原因未知")))
    return _result(mode, None, seconds=WAIT_S, slow=True,
                   message=(f"{WAIT_S:.0f} 秒内没有解析完 1 页：{LABELS[mode]} 在这台 MinerU 上很慢"
                            "（多半没有 GPU / NPU），建议用 Pipeline；这次试解析会在 MinerU 上自己跑完"))


def _field(response: httpx.Response, name: str) -> object:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get(name) if isinstance(body, dict) else None
