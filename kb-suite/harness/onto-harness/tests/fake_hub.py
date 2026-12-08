"""A fake onto-hub answering ontology-agent/v1 with fixed, synthetic events.

Two uses:

* unit tests: ``FakeHub().transport()`` is an ``httpx.MockTransport``;
* a running Swarm: ``python tests/fake_hub.py --port 8790`` serves the same
  answers over HTTP (standard library only, so it runs in the Swarm image),
  and ``GET /_records`` shows what the provider sent.

Every run streams: state, the progress list, references, a short answer with
a ``kb-card`` block, a package version artifact, usage, finished.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import re
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

ANSWER = ["已读取资料，开始构建。\n\n", "```kb-card\n{\"card\": \"crd_demo1\", \"type\": \"check\"}\n```\n\n",
          "示例本体包已生成。"]
PACKAGE_ZIP_PATH = "/v1/packages/pkg_demo00000001/versions/1.0.0/package.zip"
_RUN_EVENTS = re.compile(r"^/v1/runs/([^/]+)/events$")
_RUN_ACTION = re.compile(r"^/v1/runs/([^/]+)/(steer|cancel)$")
_SESSION_CONTEXT = re.compile(r"^/v1/sessions/([^/]+)/context$")
logger = logging.getLogger("fake_hub")


def run_events(agent: str) -> list[tuple[str, dict[str, Any]]]:
    steps = ["资料分析", "提取对象", "校验", "发布"] if agent == "modeling" else ["打开本体包", "查询数据"]
    todos = [{"id": f"s{i}", "title": title, "state": "done", "result": "完成"} for i, title in enumerate(steps)]
    events: list[tuple[str, dict[str, Any]]] = [
        ("state", {"state": "running"}),
        ("todo", {"items": todos}),
        ("reference", {"items": [
            {"kind": "kb", "id": "kb_demo", "title": "示例知识库 / 运行规程", "meta": "选用 3 份"},
            {"kind": "package", "id": "pkg_demo00000001", "title": "示例本体 v1.0.0", "meta": "基础版本",
             "locked": agent == "consumer"},
        ]}),
    ]
    events += [("output.delta", {"text": text}) for text in ANSWER]
    events += [
        ("artifact", {"items": [{"kind": "package_version", "title": "示例本体 v1.0.0", "meta": "已发布 · 当前",
                                 "link": PACKAGE_ZIP_PATH}]}),
        ("usage", {"input_tokens": 120, "output_tokens": 40}),
        ("finished", {"state": "completed"}),
    ]
    return events


def sse(events: list[tuple[str, dict[str, Any]]], after: int = 0) -> bytes:
    frames = [": keep-alive\n\n"]
    for seq, (name, data) in enumerate(events, start=1):
        if seq > after:
            frames.append(f"id: {seq}\nevent: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n")
    return "".join(frames).encode()


def package_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"name": "示例本体", "version": "1.0.0"}, ensure_ascii=False))
    return buffer.getvalue()


class FakeHub:
    """onto-hub's answers, independent of the transport; ``records`` keeps every call."""

    def __init__(self, *, events: list[tuple[str, dict[str, Any]]] | None = None) -> None:
        self.events = events
        self.records: list[dict[str, Any]] = []
        self.runs: dict[str, dict[str, Any]] = {}
        self.create_status = 201
        self._lock = threading.Lock()

    def answer(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, str, bytes]:
        parts = urlsplit(target)
        path, query = parts.path, parse_qs(parts.query)
        payload = json.loads(body) if body else {}
        with self._lock:
            self.records.append({"method": method, "path": path, "query": {k: v[-1] for k, v in query.items()},
                                 "body": payload, "headers": {k.lower(): v for k, v in headers.items()}})
        return self._route(method, path, query, payload)

    def _route(self, method: str, path: str, query: dict[str, list[str]], payload: Any) -> tuple[int, str, bytes]:
        if method == "POST" and path == "/v1/runs":
            if self.create_status != 201:
                return _json(self.create_status, {"error": {"code": "conflict", "message": "会话里已有未结束的运行"}})
            run_id = f"run_{len(self.runs) + 1}"
            self.runs[run_id] = payload
            return _json(201, {"run_id": run_id, "state": "queued"})
        match = _RUN_EVENTS.match(path)
        if method == "GET" and match:
            run = self.runs.get(match.group(1))
            if run is None:
                return _json(404, {"error": {"code": "not_found", "message": "run"}})
            after = int((query.get("after") or ["0"])[-1] or 0)
            events = self.events if self.events is not None else run_events(str(run.get("agent") or ""))
            return 200, "text/event-stream", sse(events, after)
        if method == "POST" and _RUN_ACTION.match(path):
            return _json(200, {"ok": True})
        if method == "PUT" and _SESSION_CONTEXT.match(path):
            return _json(200, {**payload, "locked": False})
        if method == "GET" and path == PACKAGE_ZIP_PATH:
            return 200, "application/zip", package_zip()
        return self._settings(method, path)

    @staticmethod
    def _settings(method: str, path: str) -> tuple[int, str, bytes]:
        if method == "GET" and path == "/v1/agents":
            return _json(200, [
                {"id": "kb-modeling", "name": "建模", "description": "本体包构建", "version": "0.9.0", "enabled": True,
                 "backend": {"contract": "modeling-agent/v1", "provider": "fake", "version": "0", "healthy": True}},
                {"id": "kb-consumer", "name": "消费", "description": "本体包消费", "version": "0.9.0", "enabled": True,
                 "backend": {"contract": "consumer-agent/v1", "provider": "fake", "version": "0", "healthy": True}},
            ])
        if method == "PUT" and path.startswith("/v1/agents/"):
            return _json(200, {"ok": True})
        if method == "GET" and path == "/v1/shared-settings":
            return _json(200, {"model": {"name": "example-model"}, "knowledge": {"kbs": 4, "packages": 4},
                               "datasources": {"connectors": 2}, "sandbox": {"enabled": True}})
        if method == "GET" and _SESSION_CONTEXT.match(path):
            return _json(200, {"agent": None, "kbs": [{"kb_id": "kb_demo", "name": "示例知识库"}],
                               "package": {"id": "pkg_demo00000001", "name": "示例本体", "version": "1.0.0",
                                           "mode": "locked"},
                               "connectors": [], "locked": False})
        return _json(404, {"error": {"code": "not_found", "message": path}})

    def handle(self, request: httpx.Request) -> httpx.Response:
        status, content_type, body = self.answer(request.method, str(request.url.raw_path, "ascii"),
                                                 dict(request.headers), request.content)
        return httpx.Response(status, headers={"content-type": content_type}, content=body)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def posted(self, path: str) -> list[dict[str, Any]]:
        return [record for record in self.records if record["method"] == "POST" and record["path"] == path]


def _json(status: int, body: Any) -> tuple[int, str, bytes]:
    return status, "application/json", json.dumps(body, ensure_ascii=False).encode()


def serve(port: int, host: str = "0.0.0.0") -> None:  # NOSONAR(S104) - a test server inside a container network
    hub = FakeHub()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            if self.path == "/_records":
                status, content_type, out = _json(200, hub.records)
            else:
                status, content_type, out = hub.answer(self.command, self.path, dict(self.headers), body)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_PUT = _reply

        def log_message(self, fmt: str, *args: Any) -> None:
            logger.info("[fake-hub] %s", fmt % args)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        ThreadingHTTPServer((host, port), Handler).serve_forever()
    finally:
        logger.removeHandler(handler)
        handler.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="fake onto-hub (ontology-agent/v1, synthetic events)")
    parser.add_argument("--port", type=int, default=8790)
    serve(parser.parse_args().port)
