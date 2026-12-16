# Tests intentionally inspect internal state and error paths.
# pylint: disable=protected-access
"""kb-manager plugin: the page's calls about declared backend mechanisms (contract section 9) reach the right
gateway routes, and browser input that could leave its URL segment is refused.

Runs without Swarm: the SDK import is stubbed, the gateway is an httpx mock transport.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

EXTENSION = Path(__file__).resolve().parents[1] / "plugin" / "kb-manager" / "extension.py"


@pytest.fixture(scope="module")
def ext() -> Any:
    try:
        import jiuwenswarm.extensions.sdk  # noqa: F401 - the real one when Swarm is installed
    except ImportError:
        sdk = types.ModuleType("jiuwenswarm.extensions.sdk")
        sdk.ApplicationPluginExtension = object
        sdk.FrontendContribution = object
        for name in ("jiuwenswarm", "jiuwenswarm.extensions"):
            sys.modules.setdefault(name, types.ModuleType(name))
        sys.modules["jiuwenswarm.extensions.sdk"] = sdk
    spec = importlib.util.spec_from_file_location("kb_manager_extension", EXTENSION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Gateway:
    """Records requests; ``routes`` maps (method, path) to a response factory."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], Any] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get((request.method, request.url.path))
        if route is None:
            return httpx.Response(501, json={"error": {"code": "unsupported", "message": "不支持"}})
        return route(request)


@pytest.fixture()
def call(ext: Any) -> Any:
    gateway = Gateway()
    plugin = ext.KbManagerPlugin()
    plugin._client = httpx.AsyncClient(base_url="https://gw", transport=httpx.MockTransport(gateway.handler))

    def run(method: str, params: dict) -> Any:
        assert method in ext.METHODS
        return asyncio.run(plugin._dispatch(method, params))

    run.gateway = gateway
    return run


def reply(status: int, **kwargs: Any) -> Callable[[httpx.Request], httpx.Response]:
    """A gateway route that answers every request with the same response."""

    def route(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(status, **kwargs)

    return route


def echo_json(request: httpx.Request) -> httpx.Response:
    """A gateway route that answers with the JSON body it was sent."""
    return httpx.Response(200, json=json.loads(request.content))


@pytest.mark.parametrize("invalid", [
    {"subject_type": "all"}, {"subject_id": ""}, {"subject_type": "tenant"},
    {"role_id": ""}, {"version": False}, {"version": 0}, {"remove": "false"},
])
def test_invalid_share_never_reaches_gateway(call, ext, invalid):
    params = {"kb_id": "dap_demo", "subject_type": "user", "subject_id": "operator_a",
              "role_id": "viewer", "version": 1, "remove": False}
    with pytest.raises(ext.RpcError) as error:
        call("shares.change", {**params, **invalid})  # NOSONAR(S4721) Pytest fixture with a mock gateway.
    assert error.value.code == "bad_request"
    assert not call.gateway.requests


def test_document_detail_asks_for_counts(call: Any) -> None:
    call.gateway.routes[("GET", "/v1/documents/d1")] = reply(200, json={"id": "d1", "chunk_count": 3})
    assert call("docs.get", {"doc_id": "d1"}) == {"id": "d1", "chunk_count": 3}
    assert call.gateway.requests[-1].url.params["counts"] == "true"


def test_document_list_can_skip_summaries_without_changing_the_default(call: Any) -> None:
    """Synthetic list requests keep optional summaries off the first document paint."""
    call.gateway.routes[("GET", "/v1/kbs/synthetic-kb/documents")] = reply(200, json={"items": [], "total": 0})
    call("docs.list", {"kb_id": "synthetic-kb", "include_summary": False})
    assert call.gateway.requests[-1].url.params["include_summary"] == "false"
    call("docs.list", {"kb_id": "synthetic-kb"})
    assert "include_summary" not in call.gateway.requests[-1].url.params
    call("docs.list", {"kb_id": "synthetic-kb", "include_summary": True})
    assert "include_summary" not in call.gateway.requests[-1].url.params


def test_action_forwards_params(call: Any) -> None:
    call.gateway.routes[("POST", "/v1/kbs/da-1/actions/rebuild_index")] = reply(
        200, json={"job": {"id": "da-job-1", "status": "queued"}})
    assert call("actions.run", {"kb_id": "da-1", "action": "rebuild_index", "params": {"full": True}}) == {
        "job": {"id": "da-job-1", "status": "queued"}}
    assert json.loads(call.gateway.requests[-1].content) == {"params": {"full": True}}


def test_document_scope_wins_and_ids_are_checked(call: Any, ext: Any) -> None:
    call.gateway.routes[("POST", "/v1/documents/d1/actions/summarize")] = reply(200, json={"result": 1})
    assert call("actions.run", {"kb_id": "k", "doc_id": "d1", "action": "summarize"}) == {"result": 1}
    for bad in (
        {"kb_id": "k", "action": "Rebuild"},
        {"kb_id": "../kbs", "action": "a"},
        {"kb_id": "a/b", "action": "a"},
        {"kb_id": "k", "action": "a", "params": [1]},
    ):
        with pytest.raises(ext.RpcError) as err:
            call("actions.run", bad)
        assert err.value.code == "bad_request"


def test_unsupported_keeps_gateway_error(call: Any, ext: Any) -> None:
    with pytest.raises(ext.RpcError) as err:
        call("jobs.list", {"kb_id": "k"})
    assert (err.value.status, err.value.code) == (501, "unsupported")


def test_views_missing_markdown_and_json(call: Any) -> None:
    call.gateway.routes[("GET", "/v1/documents/d1/views/overview")] = reply(
        200, text="# 概览", headers={"content-type": "text/markdown; charset=utf-8"})
    call.gateway.routes[("GET", "/v1/kbs/k/views/timeline")] = reply(200, json={"items": []})
    call.gateway.routes[("GET", "/v1/kbs/k/views/quality")] = reply(
        404, json={"error": {"code": "not_found", "message": "还没有"}})
    assert call("views.get", {"doc_id": "d1", "view": "overview"}) == {"media_type": "text/markdown", "content": "# 概览"}
    assert call("views.get", {"kb_id": "k", "view": "timeline"}) == {
        "media_type": "application/json",
        "content": {"items": []},
    }
    assert call("views.get", {"kb_id": "k", "view": "quality"}) == {"media_type": None, "content": None}


def test_jobs_and_settings(call: Any, ext: Any) -> None:
    call.gateway.routes[("GET", "/v1/jobs/da-j1")] = reply(200, json={"id": "da-j1"})
    call.gateway.routes[("GET", "/v1/kbs/k/jobs")] = reply(200, json={"items": []})
    call.gateway.routes[("PUT", "/v1/settings")] = echo_json
    call("jobs.get", {"job_id": "da-j1", "report": True})
    assert call.gateway.requests[-1].url.params["report"] == "true"
    call("jobs.list", {"kb_id": "k", "status": "running"})
    assert call.gateway.requests[-1].url.params["status"] == "running"
    with pytest.raises(ext.RpcError):
        call("jobs.list", {"kb_id": "k", "status": "x;y"})
    assert call("settings.put", {"backend": "da", "values": {"api_key": "******"}}) == {"api_key": "******"}
    assert call.gateway.requests[-1].url.params["backend"] == "da"
    with pytest.raises(ext.RpcError):
        call("settings.get", {})


def test_file_range(call: Any, ext: Any) -> None:
    body = bytes(range(256)) * 4

    def ranged(request: httpx.Request) -> httpx.Response:
        start, end = map(int, request.headers["range"].removeprefix("bytes=").split("-"))
        part = body[start:end + 1]
        return httpx.Response(206, content=part, headers={
            "content-type": "application/pdf", "content-range": f"bytes {start}-{start + len(part) - 1}/{len(body)}"})

    call.gateway.routes[("GET", "/v1/documents/d1/file")] = ranged
    res = call("docs.file_range", {"doc_id": "d1", "offset": 10, "length": 5})
    assert (res["offset"], res["total"], base64.b64decode(res["data"])) == (10, 1024, body[10:15])
    assert call.gateway.requests[-1].headers["range"] == "bytes=10-14"
    for bad in ({"doc_id": "d1", "length": ext.MAX_RANGE + 1}, {"doc_id": "d1", "offset": -1}):
        with pytest.raises(ext.RpcError):
            call("docs.file_range", bad)

    call.gateway.routes[("GET", "/v1/documents/d2/file")] = reply(200, content=body)
    res = call("docs.file_range", {"doc_id": "d2", "offset": 1000, "length": 100})
    assert (res["offset"], res["total"], base64.b64decode(res["data"])) == (1000, 1024, body[1000:])


def test_file_range_without_range_support_reads_only_up_to_the_slice(call: Any) -> None:
    """A 200 answer is not buffered whole: past the slice the body is no longer read."""
    served: list[int] = []

    async def chunks():  # 64 chunks of 16 bytes, no content-length
        for i in range(64):
            served.append(i)
            yield bytes([i]) * 16

    call.gateway.routes[("GET", "/v1/documents/d3/file")] = reply(200, content=chunks())
    res = call("docs.file_range", {"doc_id": "d3", "offset": 40, "length": 20})
    assert base64.b64decode(res["data"]) == bytes([2]) * 8 + bytes([3]) * 12
    assert res["total"] is None and len(served) < 10
    call.gateway.routes[("GET", "/v1/documents/d4/file")] = reply(200, content=b"abc")
    res = call("docs.file_range", {"doc_id": "d4", "offset": 0, "length": 100})
    assert (res["total"], base64.b64decode(res["data"])) == (3, b"abc")


def test_export_and_cap(call: Any, ext: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    call.gateway.routes[("GET", "/v1/documents/d1/export/md")] = reply(200, content=b"# x", headers={
        "content-type": "text/markdown", "content-disposition": "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.md"})
    res = call("docs.export", {"doc_id": "d1", "format": "md"})
    assert (res["file_name"], base64.b64decode(res["data"])) == ("报告.md", b"# x")
    with pytest.raises(ext.RpcError):
        call("docs.export", {"doc_id": "d1", "format": "../file"})
    monkeypatch.setattr(ext, "MAX_FILE_DOWNLOAD", 2)
    with pytest.raises(ext.RpcError) as err:
        call("docs.export", {"doc_id": "d1", "format": "md"})
    assert err.value.code == "too_large"


def test_folders(call: Any, ext: Any) -> None:
    call.gateway.routes[("GET", "/v1/kbs/k/documents")] = reply(200, json={"items": [], "total": 0})
    call.gateway.routes[("DELETE", "/v1/kbs/k/folders")] = reply(204)
    call("docs.list", {"kb_id": "k", "folder": "/a/b/"})
    assert call.gateway.requests[-1].url.params["folder"] == "a/b"
    call("docs.list", {"kb_id": "k"})
    assert "folder" not in call.gateway.requests[-1].url.params
    call("docs.list", {"kb_id": "k", "folder": "a", "recursive": False})
    assert call.gateway.requests[-1].url.params["recursive"] == "false"
    call("docs.list", {"kb_id": "k", "recursive": True})
    assert "recursive" not in call.gateway.requests[-1].url.params
    assert call("folders.delete", {"kb_id": "k", "path": "a/b"}) is None
    assert call.gateway.requests[-1].url.params["path"] == "a/b"
    for path in ("", "/", "a/../b", "a//b"):
        with pytest.raises(ext.RpcError):
            call("folders.delete", {"kb_id": "k", "path": path})


def test_upload_batch_reaches_gateway(call: Any) -> None:
    call.gateway.routes[("POST", "/v1/uploads")] = reply(201, json={"upload_id": "synthetic-upload"})
    call("upload.begin", {"kb_id": "k", "file_name": "synthetic.md", "file_size": 8,
                          "folder_path": "folder-a/child", "upload_batch_id": "synthetic-batch"})
    body = json.loads(call.gateway.requests[-1].content)
    assert body["upload_batch_id"] == "synthetic-batch"
    assert body["folder_path"] == "folder-a/child"


def test_evidence_keeps_colons(call: Any) -> None:
    call.gateway.routes[("GET", "/v1/evidence/d1:table:3")] = reply(200, json={"anchor_id": "d1:table:3"})
    assert call("evidence.get", {"anchor_id": "d1:table:3"}) == {"anchor_id": "d1:table:3"}


def test_mineru_setting_goes_to_the_gateway(call: Any, ext: Any) -> None:
    call.gateway.routes[("GET", "/v1/mineru")] = reply(200, json={"saved": None, "backends": []})
    call.gateway.routes[("PUT", "/v1/mineru")] = echo_json
    call.gateway.routes[("POST", "/v1/mineru/test")] = echo_json
    assert call("mineru.get", {}) == {"saved": None, "backends": []}
    call.gateway.routes[("GET", "/v1/mineru/status")] = reply(200, json={"backends": []})
    assert call("mineru.status", {}) == {"backends": []}
    setting = {"enabled": True, "api_url": "https://mineru.example.com:8000", "mode": "hybrid"}
    assert call("mineru.put", {**setting, "extra": "dropped"}) == setting
    assert call("mineru.test", {"api_url": "https://mineru.example.com:8000"}) == {
        "api_url": "https://mineru.example.com:8000",
    }
    with pytest.raises(ext.RpcError):
        call("mineru.put", {"enabled": "yes", "api_url": "https://mineru.example.com"})
    call.gateway.routes[("POST", "/v1/mineru/check")] = echo_json
    assert call("mineru.check", {"api_url": "https://mineru.example.com:8000", "mode": "vlm"}) == {
        "api_url": "https://mineru.example.com:8000", "mode": "vlm", "fresh": False}


def test_media_settings_go_to_the_gateway_per_kind(call: Any, ext: Any) -> None:
    call.gateway.routes[("GET", "/v1/media/asr")] = reply(200, json={"kind": "asr", "saved": None, "backends": []})
    call.gateway.routes[("GET", "/v1/media/video/status")] = reply(200, json={"backends": []})
    call.gateway.routes[("PUT", "/v1/media/video")] = echo_json
    call.gateway.routes[("POST", "/v1/media/asr/test")] = echo_json
    assert call("media.get", {"kind": "asr"}) == {"kind": "asr", "saved": None, "backends": []}
    assert call("media.status", {"kind": "video"}) == {"backends": []}
    setting = {"enabled": True, "api_url": "", "model": "vision-model", "api_key": "******"}
    assert call("media.put", {"kind": "video", **setting, "extra": "dropped"}) == setting
    assert call("media.test", {"kind": "asr", "api_url": "https://asr.example.com", "model": "whisper-1"}) == {
        "api_url": "https://asr.example.com", "api_key": "", "model": "whisper-1"}
    for bad in ({"kind": "music"}, {"kind": "../mineru"}, {}):
        with pytest.raises(ext.RpcError):
            call("media.get", bad)
    with pytest.raises(ext.RpcError):
        call("media.put", {"kind": "asr", "enabled": "yes"})


def test_settings_test_forwards_values_with_extended_timeout(call):
    rpc = call
    call.gateway.routes[("POST", "/v1/settings/test")] = echo_json
    values = {"kind": "chat", "name": "synthetic-model", "base_url": "https://model.example.com/v1"}
    assert rpc("settings.test", {"backend": "wk", "values": values}) == values
    request = call.gateway.requests[-1]
    assert request.url.params["backend"] == "wk"
    assert request.extensions["timeout"]["read"] == 150.0


@pytest.mark.parametrize("params", [{"backend": "wk", "values": []}, {"backend": "wk"},
                                    {"backend": "../wk", "values": {}}])
def test_settings_test_rejects_invalid_params(call, ext, params):
    rpc = call
    with pytest.raises(ext.RpcError) as error:
        rpc("settings.test", params)
    assert error.value.code == "bad_request"
    assert not call.gateway.requests


def test_settings_put_has_extended_timeout(call):
    rpc = call
    call.gateway.routes[("PUT", "/v1/settings")] = echo_json
    assert rpc("settings.put", {"backend": "wk", "values": {"chat": {}}}) == {"chat": {}}
    assert call.gateway.requests[-1].extensions["timeout"]["read"] == 150.0
