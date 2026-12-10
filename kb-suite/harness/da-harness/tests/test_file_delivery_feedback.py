"""Synthetic file failures remain visible without changing the analysis outcome."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from openjiuwen.harness_protocol import OutputEvent, TurnEventKind, TurnLifecycleEvent

import deepanalyze_harness.harness as harness_module
from test_harness import context, make, payloads, run_turn
from test_items import CSV, CSV_PATH, CSV_URL, FileDA, items, push_file, turn


def delivery_notices(events: list) -> list[str]:
    return [str(event.content) for event in payloads(events, OutputEvent)
            if str(event.content).startswith("\n【文件未交付：")]


def assert_visible_failure(events: list, code: str) -> None:
    notices = delivery_notices(events)
    assert len(notices) == 1 and code in notices[0]
    assert "分析任务将继续" in notices[0]
    assert not items(events, "file")
    assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
    # Only adapter-controlled descriptions may be shown. Never echo remote input.
    forbidden_values = (
        "s3cret", "https://", "access_token=", "sensitive-error-detail", "../../../", "/api/sessions/",
    )
    for value in forbidden_values:
        assert value not in notices[0]


@pytest.mark.parametrize(("name", "url", "code"), [
    ("report.csv", "https://service.example.net/private?access_token=synthetic", "FILE_ORIGIN_REFUSED"),
    ("..", CSV_URL, "FILE_NAME_INVALID"),
    ("\x00", CSV_URL, "FILE_NAME_INVALID"),
])
async def test_invalid_file_reference_is_visible_and_not_requested(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, url: str, code: str,
) -> None:
    fake = FileDA()
    fake.run_stream = turn(*push_file(name, url))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert_visible_failure(events, code)
        assert not fake.downloads() and list(tmp_path.iterdir()) == []
    finally:
        await harness.stop()


async def test_no_workspace_reports_delivery_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FileDA()
    fake.run_stream = turn(*push_file("report.csv", CSV_URL))
    harness = make(fake, monkeypatch)
    await harness.start(context())
    try:
        assert_visible_failure(await run_turn(harness), "FILE_WORKSPACE_MISSING")
        assert not fake.downloads()
    finally:
        await harness.stop()


@pytest.mark.parametrize(("status", "code"), [(404, "FILE_NOT_FOUND"), (403, "FILE_HTTP_REFUSED"),
                                               (500, "FILE_HTTP_REFUSED")])
async def test_http_failure_is_visible_without_echoing_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int, code: str,
) -> None:
    class RefusingDA(FileDA):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == CSV_PATH:
                return httpx.Response(status, text="sensitive-error-detail")
            return super().handler(request)

    fake = RefusingDA()
    fake.run_stream = turn(*push_file("report.csv", CSV_URL))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert_visible_failure(events, code)
        assert str(status) in delivery_notices(events)[0]
        assert list(tmp_path.iterdir()) == []
    finally:
        await harness.stop()


@pytest.mark.parametrize("declared", [True, False])
async def test_declared_and_streamed_oversize_report_limit_and_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, declared: bool,
) -> None:
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"123"
            yield b"456"

    class OversizeDA(FileDA):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == CSV_PATH:
                headers = {"content-length": "6"} if declared else {}
                return httpx.Response(200, headers=headers, stream=Chunks())
            return super().handler(request)

    fake = OversizeDA()
    fake.run_stream = turn(*push_file("report.csv", CSV_URL))
    harness = make(fake, monkeypatch, max_file_bytes=4)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert_visible_failure(events, "FILE_TOO_LARGE")
        assert "4 字节" in delivery_notices(events)[0]
        assert list(tmp_path.iterdir()) == [], "partial files must be removed after streamed overflow"
    finally:
        await harness.stop()


async def test_download_failure_does_not_leak_exception_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    class UnavailableDA(FileDA):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == CSV_PATH:
                raise httpx.ConnectError("https://service.example.net/private?access_token=synthetic",
                                         request=request)
            return super().handler(request)

    fake = UnavailableDA()
    fake.run_stream = turn(*push_file("report.csv", CSV_URL))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        assert_visible_failure(await run_turn(harness), "FILE_DOWNLOAD_FAILED")
        assert list(tmp_path.iterdir()) == []
    finally:
        await harness.stop()


async def test_publish_failure_reports_safe_reason_and_cleans_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    def fail_publish(*_args):
        raise PermissionError("sensitive-error-detail")

    fake = FileDA()
    fake.files[CSV_PATH] = CSV
    fake.run_stream = turn(*push_file("report.csv", CSV_URL))
    monkeypatch.setattr(harness_module, "_publish", fail_publish)
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        assert_visible_failure(await run_turn(harness), "FILE_PUBLISH_FAILED")
        assert list(tmp_path.iterdir()) == []
    finally:
        await harness.stop()


async def test_successful_delivery_has_no_failure_notice_or_overwrite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    original = tmp_path / "report.csv"
    original.write_bytes(b"synthetic existing content")
    fake = FileDA()
    fake.files[CSV_PATH] = CSV
    fake.run_stream = turn(*push_file("report.csv", CSV_URL))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert delivery_notices(events) == []
        assert original.read_bytes() == b"synthetic existing content"
        delivered = items(events, "file")
        assert len(delivered) == 1
        assert Path(delivered[0].event.data["path"]).read_bytes() == CSV
        assert sorted(path.name for path in tmp_path.iterdir()) == ["report (1).csv", "report.csv"]
    finally:
        await harness.stop()


async def test_existing_symlink_cannot_redirect_delivery_outside_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "existing.csv"
    outside.write_bytes(b"synthetic protected content")
    (work / "report.csv").symlink_to(outside)
    fake = FileDA()
    fake.files[CSV_PATH] = CSV
    fake.run_stream = turn(*push_file("report.csv", CSV_URL))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(work)))
    try:
        events = await run_turn(harness)
        assert delivery_notices(events) == []
        assert outside.read_bytes() == b"synthetic protected content"
        assert Path(items(events, "file")[0].event.data["path"]) == work / "report (1).csv"
        assert (work / "report (1).csv").read_bytes() == CSV
        assert not list(work.glob("*.part"))
    finally:
        await harness.stop()
