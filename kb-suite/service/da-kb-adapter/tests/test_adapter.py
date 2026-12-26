from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from da_kb_adapter import mapping, office, personal_parsers
from fastapi.testclient import TestClient
from kb_provider_kit import ProviderError
from kb_provider_kit.parsing import ParseResult, mineru_client

from da_kb_adapter import app as app_mod
from da_kb_adapter.app import DaKb, create_app
from da_kb_adapter.mapping import split_chunks

FULLTEXT = "# 泵房规程\n\n循环泵出口压力低于 0.3 MPa 时联锁停机。\n\n每班记录出口压力。"


class FakeDa:
    """DeepAnalyze /api/knowledge with one knowledge base (synthetic data).

    ``platform`` makes it the platform's knowledge service: no /api/settings, and
    501 for the routes the platform has not taken over. The routes beyond the
    core contract live in ``FakeDaExtras`` (below).
    """

    def __init__(self, structured: bool = False, platform: bool = False) -> None:
        self.structured = structured
        self.platform = platform
        self.extras = FakeDaExtras(self)
        self.calls: list[tuple[str, str, dict]] = []
        self.docs = [{"id": "d1", "kb_id": "k1", "filename": "泵房规程.md", "file_type": "md", "file_size": "120",
                      "folder_path": "", "status": "ready", "updated_at": "2026-01-01T00:00:00Z"},
                     {"id": "d2", "kb_id": "k1", "filename": "坏.pdf", "file_type": "pdf", "status": "error",
                      "processing_error": "Cancelled by user"}]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/knowledge")
        body = (
            json.loads(request.content)
            if request.headers.get("content-type", "").startswith("application/json") and request.content
            else {}
        )
        self.calls.append(
            (
                request.method,
                path,
                {
                    "body": body,
                    "params": dict(request.url.params),
                    "raw": request.content,
                    "headers": dict(request.headers),
                },
            )
        )
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        handled = self.extras(request, path, body)
        if handled is not None:
            return handled
        if path == "/kbs" and request.method == "GET":
            return httpx.Response(200, json={"knowledgeBases": [{"id": "k1", "name": "规程库", "description": None}]})
        if path == "/kbs" and request.method == "POST":
            return httpx.Response(201, json={"id": "k2", "name": body["name"]})
        if path == "/kbs/k1/documents":
            return httpx.Response(200, json={"documents": self.docs})
        m = re.match(r"^/kbs/k1/documents/([^/]+)/status$", path)
        if m:
            if any(d["id"] == m.group(1) for d in self.docs):
                return httpx.Response(200, json={"docId": m.group(1), "status": "ready"})
            return httpx.Response(404, json={"error": "Document not found"})
        if path == "/k1/expand":
            level = body["level"]
            if level == "L1" and body.get("format") == "dt" and self.extras.doctags:
                return httpx.Response(200, json={"content": self.extras.doctags, "level": "L1", "pageId": "p-dt"})
            if level == "L2" and self.extras.l2 is not None:
                content, source = self.extras.l2
                return httpx.Response(200, json={"content": content, "level": "L2", "pageId": "p-l2", "source": source})
            if level == "L1":
                return httpx.Response(200, json={"content": self.extras.l1_text, "level": "L1", "pageId": "p-l1"})
            if level == "L0":
                return httpx.Response(200, json={"content": self.extras.abstract, "level": "L0", "pageId": "p-l0"})
            return httpx.Response(404, json={"error": "No page found"})
        m = re.match(r"^/kbs/k1/pages/([^/]+)$", path)
        if m and m.group(1) == "p-dt":
            return httpx.Response(200, json={"id": "p-dt", "level": "L1", "pageType": "structure_dt", "docId": "d1"})
        if m:
            if request.url.params.get("level") == "L2":
                return httpx.Response(
                    200, json={"id": "p-l2", "level": "L2", "pageType": "fulltext", "content": FULLTEXT}
                )
            page_type = "structure_md" if self.structured else "overview"
            return httpx.Response(200, json={"id": m.group(1), "level": "L1", "pageType": page_type, "docId": "d1"})
        if path == "/search":
            results = [
                {"pageId": "p-l1", "kbId": "k1", "docId": "d1", "pageType": "overview", "title": "Overview: d1",
                 "score": 0.03, "snippet": "<mark>出口压力</mark>低于", "anchorId": "d1:paragraph:3"},
                {"pageId": "r1", "kbId": "k1", "docId": None, "pageType": "report", "title": "报告", "score": 0.02},
            ]
            if request.url.params.get("kbIds"):
                # as if DA ignored kbIds: a hit outside the requested knowledge bases must not get through
                results.append({"pageId": "p-x", "kbId": "k2", "docId": "d7", "pageType": "overview",
                                "title": "Overview: d7", "score": 0.01, "snippet": "范围外"})
            return httpx.Response(200, json={"results": results})
        if path == "/kbs/k1/upload":
            return httpx.Response(201, json={"id": "d9", "filename": "x.md", "fileType": "md", "status": "uploaded"})
        if path.startswith("/kbs/k1/process/"):
            return httpx.Response(200, json={"status": "queued"})
        if path == "/kbs/k1/documents/d1" and request.method == "DELETE":
            return httpx.Response(200, json={"id": "d1", "deleted": True})
        return httpx.Response(404, json={"error": "Not found", "detail": path})


OVERVIEW = "# 结构化概览\n\n泵房规程规定了出口压力阈值。"
FILE_BYTES = bytes(range(120))
NOT_MIGRATED = re.compile(
    r"^/kbs/[^/]+/(regenerate-abstracts|quality-report|preprocess(/.*)?|"
    r"documents/[^/]+/(regenerate-abstract|quality-audit|export/[^/]+))$")


def _json(status: int, data, **headers) -> httpx.Response:
    return httpx.Response(status, json=data, headers=headers)


class FakeDaExtras:
    """DA routes beyond the core contract: actions, preprocessing, views, reports, settings, preview."""

    def __init__(self, fake: FakeDa) -> None:
        self.fake = fake
        self.now = datetime(2026, 1, 2, tzinfo=timezone.utc)
        self.down = False
        self.abstract = "泵房规程摘要"
        self.overview = OVERVIEW
        # the structure page's text (DA's L1 of a structured document)
        self.l1_text = "LLM 概览"
        self.raw: dict | None = None
        self.raw_reads = 0
        # DA's L1 as DocTags (a structure_dt page), and its L2 as expand hands it back: (content, source)
        self.doctags: str | None = None
        self.l2: tuple[str, str] | None = None
        self.mineru_status: dict = {"connected": False, "enabled": False}
        self.leveled: dict | None = None
        self.pre_status: dict = {"running": False, "lastReport": None}
        self.report_md: str | None = None
        self.audited = False
        self.anchors: dict[str, dict] = {}
        self.structure_map: list = []
        self.events: list = []
        self.reports = [{"id": "r1", "title": "泵房分析报告", "updatedAt": "2026-01-01T08:00:00Z"}]
        self.graph_nodes: list = [{"id": "p-l0", "label": "Abstract: d1", "type": "document"},
                                  {"id": "r1", "label": "泵房分析报告", "type": "report"}]
        self.graph_edges: list = []
        self.graph_truncated = False
        self.wiki_pages = {
            "r1": {"id": "r1", "pageType": "report", "title": "泵房分析报告",
                   "content": "# 泵房分析报告\n\n> 生成于测试\n\n出口压力偏低的原因分析。", "links": []},
            "p-l0": {"id": "p-l0", "pageType": "abstract", "title": "Abstract: d1", "links": []},
            "p-ov": {"id": "p-ov", "pageType": "overview", "title": "Overview: d1", "links": []},
            "p-l1": {"id": "p-l1", "pageType": "overview", "title": "Overview: d1", "links": []},
        }
        self.pages = {"p-l0": {"pageType": "abstract", "docId": "d1"}, "p-ov": {"pageType": "overview", "docId": "d1"},
                      "e1": {"pageType": "entity", "docId": None, "title": "循环泵"},
                      "e2": {"pageType": "entity", "docId": None, "title": "冷却塔"}}
        self.settings = {
            "/providers": {
                "defaults": {"main": "main-llm", "summarizer": "main-llm", "embedding": "emb", "vlm": ""},
                "providers": [
                    {
                        "id": "main-llm",
                        "name": "主力模型",
                        "type": "openai-compatible",
                        "model": "qwen-plus",
                        "apiKey": "••••••••abcd",
                        "enabled": True,
                        "endpoint": "https://llm.example.com/v1",
                        "maxTokens": 0,
                    },
                    {
                        "id": "emb",
                        "name": "emb",
                        "type": "openai-compatible",
                        "model": "text-embedding-v4",
                        "apiKey": "",
                        "enabled": True,
                        "endpoint": "https://emb.example.com/v1",
                        "dimension": 1024,
                    },
                ],
            },
            "/docling-config": {
                "ocr": True,
                "ocr_engine": "rapidocr",
                "table_mode": "accurate",
                "use_vlm": False,
                "vlm_mode": "inline",
                "vlm_api_url": "",
                "parallelism": 5,
                "layout_model": "x",
            },
            "/mineru-config": {
                "apiUrl": "https://mineru.example.com",
                "defaultBackend": "pipeline",
                "defaultLang": "ch",
                "formulaEnable": True,
                "tableEnable": True,
                "imageAnalysis": True,
                "timeout": 600,
                "enabled": False,
            },
            "/vlm-config": {
                "thinkingEnabled": False,
                "thinkingParamType": "chat_template_kwargs",
                "maxTokens": 0,
                "timeoutMs": 300000,
            },
            "/pipeline-strategies": [
                {
                    "fileType": "pdf",
                    "pipelines": [{"pipeline": "mineru", "priority": 1}, {"pipeline": "docling", "priority": 2}],
                },
                {"fileType": "spreadsheet", "pipelines": [{"pipeline": "native", "priority": 1}]},
            ],
            "/parsing-priority-mode": {"mode": "quality", "config": {}},
            "auto_process": "true",
        }
        self.writes: list[tuple[str, object]] = []

    def dated(self, data) -> httpx.Response:
        return _json(200, data, date=format_datetime(self.now, usegmt=True))

    def __call__(self, request: httpx.Request, path: str, body: dict) -> httpx.Response | None:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        full, method, params = request.url.path, request.method, request.url.params
        if full.startswith("/api/settings"):
            if self.fake.platform:
                return _json(404, {"error": "Not found"})
            return self.setting(method, full.removeprefix("/api/settings"), body)
        if self.fake.platform and full.startswith("/api/knowledge") and NOT_MIGRATED.match(path):
            return _json(501, {"error": "本期未迁移到知识服务", "notMigrated": True})
        if "kb-adapter-probe" in full or "doc-adapter-probe" in full:
            if full.startswith("/api/preview/anchors/"):
                return _json(404, {"error": "Anchor not found"})
            return _json(404, {"error": "Knowledge base not found"})
        if full.startswith("/api/preview"):
            sub = full.removeprefix("/api/preview")
            if sub.startswith("/anchors/"):
                found = self.anchors.get(sub.removeprefix("/anchors/"))
                return _json(200, found) if found else _json(404, {"error": "Anchor not found"})
            if sub == "/kbs/k1/documents/d1/structure-map":
                return _json(200, {"structureMap": self.structure_map})
            if sub == "/kbs/k1/documents/d1/preview/raw":
                self.raw_reads += 1
                return _json(200, {"content": self.raw}) if self.raw else _json(404, {"error": "Raw data not found"})
            return None
        if full.startswith("/api/reports"):
            sub = full.removeprefix("/api/reports")
            if sub == "/reports/kb/k1":
                return _json(200, {"kbId": "k1", "reports": self.reports})
            if sub == "/reports/r1/sources":
                return _json(200, {"sources": [{"docId": "d1", "originalName": "泵房规程.md"}]})
            if sub == "/timeline/k1":
                return _json(200, {"kbId": "k1", "events": self.events, "totalCount": len(self.events)})
            if sub == "/graph/k1":
                return _json(200, {"kbId": "k1", "nodes": self.graph_nodes, "edges": self.graph_edges,
                                   **({"truncated": True} if self.graph_truncated else {})})
            return None
        return self.knowledge(method, path, params, body)

    def knowledge(self, method: str, path: str, params, body: dict) -> httpx.Response | None:
        docs = self.fake.docs
        if path == "/kbs/k1" and method == "GET":
            return self.dated({"id": "k1", "name": "规程库"})
        if path in ("/kbs/k1/process-all", "/kbs/k1/reindex") and method == "POST":
            return self.dated({"enqueued": len(docs)})
        if path == "/kbs/k1/preprocess" and method == "POST":
            if self.pre_status.get("running"):
                return _json(409, {"error": "该知识库已有预处理任务正在运行"})
            return self.dated({"message": "预处理已启动", "sessionId": "s1", "kbId": "k1"})
        if path == "/kbs/k1/preprocess/status":
            return self.dated(self.pre_status)
        if path == "/kbs/k1/preprocess/cancel":
            running = bool(self.pre_status.get("running"))
            self.pre_status = {**self.pre_status, "running": False, **({"lastStatus": "failed"} if running else {})}
            return _json(200, {"cancelled": running})
        if path == "/kbs/k1/preprocess/report":
            if self.report_md is None:
                return _json(404, {"error": "Report not generated yet"})
            return _json(200, {"report": self.report_md, "stats": None})
        if path == "/kbs/k1/regenerate-abstracts":
            self.abstract = "补全后的摘要"
            return _json(200, {"kbId": "k1", "total": 2, "results": [
                {"docId": "d1", "filename": "泵房规程.md", "status": "regenerated"},
                {"docId": "d2", "filename": "坏.pdf", "status": "skipped_not_ready"}]})
        if path == "/kbs/k1/rebuild-embeddings":
            return _json(200, {"kbId": "k1", "status": "completed", "provider": "emb", "dimension": 1024})
        if path == "/kbs/k1/documents/d1/regenerate-abstract":
            self.abstract = "重新生成的摘要"
            return _json(200, {"documentId": "d1", "status": "regenerated"})
        if path == "/kbs/k1/documents/d1/quality-audit":
            self.audited = True
            return _json(200, {"docId": "d1", "score": 62, "issues": ["表格缺表头"],
                               "reExtracted": params.get("reExtract") == "true", "modelUsed": "vlm-x"})
        if path == "/kbs/k1/quality-report":
            audit = {"score": 62, "issues": ["表格缺表头"], "auditedAt": "2026-01-01T09:00:00Z"} if self.audited else None
            return _json(200, {"kbId": "k1", "documents": [
                {"docId": "d1", "filename": "泵房规程.md", "qualityAudit": audit},
                {"docId": "d2", "filename": "坏.pdf", "qualityAudit": None}]})
        if path == "/kbs/k1/documents/d1/download":
            return httpx.Response(
                200,
                content=FILE_BYTES,
                headers={
                    "content-type": "application/octet-stream",
                    "content-disposition": 'attachment; filename="x.md"',
                },
            )
        if path == "/kbs/k1/documents/d1/original":
            found = re.match(r"bytes=(\d+)-(\d*)", self.fake.calls[-1][2]["headers"].get("range", ""))
            if not found:
                return httpx.Response(200, content=FILE_BYTES, headers={"accept-ranges": "bytes"})
            start = int(found.group(1))
            end = int(found.group(2)) if found.group(2) else len(FILE_BYTES) - 1
            return httpx.Response(206, content=FILE_BYTES[start:end + 1], headers={
                "content-range": f"bytes {start}-{end}/{len(FILE_BYTES)}", "accept-ranges": "bytes",
                "content-type": "application/octet-stream"})
        m = re.match(r"^/kbs/k1/documents/d1/export/(.+)$", path)
        if m:
            if m.group(1) == "markdown" and self.fake.structured:
                return httpx.Response(200, text="## 泵房规程\n\n结构化正文", headers={"content-type": "text/markdown"})
            if m.group(1) == "structure-bundle":
                return _json(200, {"docId": "d1", "pages": [], "anchors": []})
            return _json(404, {"error": "No structure pages found"})
        if path == "/kbs/k1/folder" and method == "DELETE":
            return _json(200, {"kbId": "k1", "deleted": 1})
        m = re.match(r"^/k1/wiki/(.+)$", path)
        if m:
            found = self.wiki_pages.get(m.group(1))
            return _json(200, found) if found else _json(404, {"error": "Page not found"})
        m = re.match(r"^/kbs/k1/pages/([^/]+)$", path)
        if m and params.get("pageType") == "overview":
            if self.fake.structured:
                return _json(200, {"id": "p-l1", "level": "L1", "pageType": "structure_md", "docId": "d1"})
            return _json(
                200, {"id": "p-ov", "level": "L1", "pageType": "overview", "docId": "d1", "content": self.overview}
            )
        if m and m.group(1) in self.pages and not params.get("level"):
            page = self.pages[m.group(1)]
            return _json(200, {"id": m.group(1), "title": page.get("title") or m.group(1), **page})
        if path == "/search" and self.leveled is not None:
            return _json(200, {"results": self.leveled})
        if path == "/search" and params.get("levels"):
            return _json(
                200,
                {
                    "results": {
                        "L0": [
                            {
                                "pageId": "p-l0",
                                "kbId": "k1",
                                "docId": "d1",
                                "title": "Abstract: d1",
                                "score": 0.5,
                                "snippet": "摘要命中",
                            }
                        ],
                        "L2": [
                            {
                                "pageId": "p-l2",
                                "kbId": "k1",
                                "docId": "d1",
                                "title": "Document: d1",
                                "score": 0.9,
                                "snippet": "全文<mark>命中</mark>",
                                "anchorId": "d1:paragraph:1",
                            }
                        ],
                    }
                },
            )
        return None

    def setting(self, method: str, path: str, body):
        store = self.settings
        if method != "GET":
            self.writes.append((path, body))
        if path == "/providers":
            return _json(200, store["/providers"])
        if path == "/mineru-status":
            return _json(200, self.mineru_status)
        m = re.match(r"^/providers/([^/]+)$", path)
        if m:
            providers = store["/providers"]["providers"]
            found = next((p for p in providers if p["id"] == m.group(1)), None)
            if method == "GET":
                return _json(200, found) if found else _json(404, {"error": "Provider not found"})
            stored = dict(body)
            if str(stored.get("apiKey", "")).startswith("••••••••"):
                stored["apiKey"] = found["apiKey"]
            elif stored.get("apiKey"):
                stored["apiKey"] = "••••••••" + stored["apiKey"][-4:]
            providers[providers.index(found)] = stored
            return _json(200, {"success": True})
        if path == "/defaults" and method == "PUT":
            store["/providers"]["defaults"].update(body)
            return _json(200, {"success": True})
        if path == "/key/auto_process":
            if method == "PUT":
                store["auto_process"] = json.dumps(body["value"])
            return _json(200, {"key": "auto_process", "value": store["auto_process"]})
        if path in ("/docling-config", "/mineru-config", "/vlm-config"):
            if method == "PUT":
                store[path].update(body)
            return _json(200, store[path])
        if path == "/pipeline-strategies":
            if method == "PUT":
                store[path] = body
            return _json(200, store[path])
        if path == "/parsing-priority-mode":
            if method == "PUT":
                store[path] = {"mode": body["mode"], "config": {}}
            return _json(200, store[path])
        return None


def _client(fake: FakeDa, monkeypatch) -> TestClient:
    monkeypatch.setenv("DA_KB_ADAPTER_KEY", "adapter-key")
    app_mod.get_settings.cache_clear()
    backend = DaKb(httpx.AsyncClient(base_url="https://da.example.com", transport=httpx.MockTransport(fake)))
    return TestClient(create_app(backend), headers={"Authorization": "Bearer adapter-key"})


@pytest.fixture
def fake():
    return FakeDa()


@pytest.fixture
def client(fake, monkeypatch):
    with _client(fake, monkeypatch) as c:
        yield c
    app_mod.get_settings.cache_clear()


def test_capabilities(client):
    caps = client.get("/v1/capabilities").json()
    assert caps["provider"]["type"] == "deepanalyze" and "pdf" not in caps["file_types"]
    # DA has no JSON L2 locator data; its abstracts, overviews and reports are readable as a wiki
    assert "wiki.read" in caps["features"] and "content.L2" not in caps["features"]


def test_kbs_count_statuses(client):
    kb = client.get("/v1/kbs").json()["items"][0]
    assert kb["id"] == "da_k1"
    assert kb["stats"] == {"documents": 2, "completed": 1, "processing": 0, "queued": 0, "failed": 0, "cancelled": 1}


def test_documents_map_status_and_size(client):
    docs = client.get("/v1/kbs/da_k1/documents").json()["items"]
    assert [(d["id"], d["parse_status"]) for d in docs] == [("da_d1", "completed"), ("da_d2", "cancelled")]
    assert docs[0]["file_size"] == 120 and docs[0]["title"] == "泵房规程"
    filtered = client.get("/v1/kbs/da_k1/documents", params={"status": "completed"}).json()
    assert filtered["total"] == 1


def test_document_list_carries_cached_summaries(client, fake):
    # A folder listing only needs metadata, so it must not fetch a page per completed document.
    light = client.get("/v1/kbs/da_k1/documents", params={"include_summary": "false"}).json()
    assert light["total"] == 2 and light["items"][0]["summary"] is None
    assert not any(call[1] == "/k1/expand" for call in fake.calls)
    assert client.get("/v1/kbs/da_k1/documents").json()["items"][0]["summary"] == "泵房规程摘要"
    calls = len([c for c in fake.calls if c[1] == "/k1/expand"])
    client.get("/v1/kbs/da_k1/documents")
    assert len([c for c in fake.calls if c[1] == "/k1/expand"]) == calls


def test_late_summary_visible_without_document_version_change(client, fake):
    fake.extras.abstract = ""
    assert client.get("/v1/kbs/da_k1/documents").json()["items"][0]["summary"] is None
    fake.extras.abstract = "补全后的摘要"
    assert client.get("/v1/documents/da_d1").json()["summary"] == fake.extras.abstract
    assert client.get("/v1/kbs/da_k1/documents").json()["items"][0]["summary"] == fake.extras.abstract


def test_document_lookup_finds_the_kb_and_summary(client):
    doc = client.get("/v1/documents/da_d1").json()
    assert doc["kb_id"] == "da_k1" and doc["summary"] == "泵房规程摘要"
    assert client.get("/v1/documents/da_nope").status_code == 404


def test_l1_is_full_text_when_da_only_has_an_overview(client):
    assert client.get("/v1/documents/da_d1/content", params={"level": "L1"}).text == FULLTEXT
    r = client.get("/v1/documents/da_d1/content", params={"level": "L2"})
    assert r.status_code == 501 and r.json()["error"]["code"] == "unsupported"


def test_l1_is_the_structure_page_when_present(monkeypatch):
    with _client(FakeDa(structured=True), monkeypatch) as c:
        assert c.get("/v1/documents/da_d1/content", params={"level": "L1"}).text == "LLM 概览"


def test_chunks_split_l1(client):
    page = client.get("/v1/documents/da_d1/chunks").json()
    assert page["total"] == 1 and page["items"][0]["id"] == "da_d1.0" and page["items"][0]["line_start"] == 1


def test_split_chunks_respects_paragraphs():
    text = ("段落一。" * 100) + "\n\n" + ("段落二。" * 100)
    pieces = split_chunks(text, size=500)
    assert len(pieces) == 2 and pieces[1][0] == 3 and pieces[1][2].startswith("段落二")


def test_search_prefixes_anchors_and_keeps_reports_as_wiki_hits(client):
    data = client.post("/v1/search", json={"query": "出口压力", "kb_ids": ["da_k1"], "top_k": 5}).json()
    hit, report = data["items"]
    assert hit["doc_id"] == "da_d1" and hit["anchor_id"] == "da_d1:paragraph:3"
    assert hit["content"] == "出口压力低于" and hit["title"] == "泵房规程.md"
    # an agent report has no document: it is a wiki page
    assert report["chunk_type"] == "wiki_page" and report["doc_id"] is None
    assert report["wiki_slug"] == "report/r1" and report["wiki_type"] == "concept" and report["kb_id"] == "da_k1"
    # without the wiki only document hits remain
    data = client.post("/v1/search", json={"query": "出口压力", "kb_ids": ["da_k1"], "include_wiki": False}).json()
    assert [h["doc_id"] for h in data["items"]] == ["da_d1"]


def test_text_becomes_a_markdown_upload(client, fake):
    doc = client.post("/v1/kbs/da_k1/documents/text", json={"title": "巡检/记录", "text": "正文"}).json()
    assert doc["id"] == "da_d9" and doc["parse_status"] == "pending"
    assert 'filename="巡检_记录.md"'.encode() in fake.calls[-1][2]["raw"]


def test_create_only_upload_accepts_da_collision_names_and_never_opts_into_dedupe(monkeypatch):
    """Synthetic DA responses follow its exclusive-create and suffix-on-collision contract."""
    created = []

    def upload(request):
        assert request.method == "POST" and request.url.path.endswith("/kbs/k1/upload")
        assert "dedupe" not in request.url.params and b'name="dedupe"' not in request.content
        assert _file_part(request.content)[0] == "demo.md"
        created.append(_file_part(request.content)[1])
        index = len(created)
        filename = "demo.md" if index == 1 else f"demo_{index-1}.md"
        return httpx.Response(201, json={"id": f"new{index}", "kbId": "k1", "filename": filename})

    with _client(upload, monkeypatch) as client:
        for index, data in enumerate((b"same", b"same", b"different"), start=1):
            response = client.post("/v1/kbs/da_k1/documents?dedupe=true", files={"file": ("demo.md", data)},
                                   data={"dedupe": "true", "overwrite": "true", "doc_id": "da_new1"})
            assert response.status_code == 201
            assert response.json()["id"] == f"da_new{index}"
            assert response.json()["file_name"] == ("demo.md" if index == 1 else f"demo_{index-1}.md")
    assert created == [b"same", b"same", b"different"]


@pytest.mark.parametrize("status,fields", [(200, {"deduplicated": True}), (201, {"deduplicated": True}),
                                          (201, {"kbId": "other"})])
def test_upload_does_not_return_existing_or_foreign_documents(monkeypatch, status, fields):
    def upload(request):
        return httpx.Response(status, json={"id": "private_document", "filename": "private.md", **fields})

    with _client(upload, monkeypatch) as client:
        response = client.post("/v1/kbs/da_k1/documents/text", json={"text": "demo", "dedupe": True})
        assert response.status_code == 502
        assert "private" not in response.text


def test_reprocess_forces_a_rerun(client, fake):
    client.post("/v1/documents/da_d1/reprocess")
    assert fake.calls[-1][1] == "/kbs/k1/process/d1" and fake.calls[-1][2]["params"] == {"force": "true"}


def test_backend_errors_keep_status(client):
    r = client.get("/v1/kbs/da_k9")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("operation", ["library", "chapter"])
@pytest.mark.parametrize("failure, code", [
    (httpx.ConnectError, "request_not_sent"),
    (httpx.ConnectTimeout, "request_not_sent"),
    (httpx.PoolTimeout, "request_not_sent"),
    (httpx.WriteTimeout, "backend_unavailable"),
    (httpx.ReadTimeout, "backend_unavailable"),
    (502, "backend_error"),
])
def test_create_reports_only_confirmed_unsent_requests(monkeypatch, operation, failure, code):
    def unavailable(request):
        if isinstance(failure, int):
            return httpx.Response(failure, json={"error": "request_not_sent"})
        raise failure("synthetic transport failure", request=request)

    with _client(unavailable, monkeypatch) as client:
        if operation == "library":
            response = client.post("/v1/kbs", json={"name": "synthetic"})
        else:
            response = client.post("/v1/kbs/da_k1/documents", files={"file": ("demo.md", b"# synthetic")})
        assert response.status_code == 502
        assert response.json().get("error", {}).get("code") == code
        assert client.get("/v1/kbs").json().get("error", {}).get("code") != "request_not_sent"


def test_structure_and_grep_use_the_full_text(client):
    win = client.get("/v1/documents/da_d1/structure", params={"heading": "泵房规程"}).json()
    assert "联锁停机" in win["content"] and win["anchors"][0]["id"].startswith("da_d1:")
    data = client.post("/v1/grep", json={"pattern": "出口压力"}).json()
    assert [m["doc_id"] for m in data["matches"]] == ["da_d1"] and data["total_matches"] == 2


def test_chunked_upload_ingests_through_da(client, fake, tmp_path, monkeypatch):
    monkeypatch.setenv("DA_KB_UPLOAD_DIR", str(tmp_path))
    app_mod.get_settings.cache_clear()
    begin = client.post("/v1/uploads", json={"kb_id": "da_k1", "file_name": "x.md", "file_size": 2}).json()
    client.put(f"/v1/uploads/{begin['upload_id']}/parts/0", content=b"ab")
    doc = client.post(f"/v1/uploads/{begin['upload_id']}/complete").json()
    assert doc["id"] == "da_d9" and fake.calls[-1][1] == "/kbs/k1/upload"
    assert client.post("/v1/uploads", json={"kb_id": "k1", "file_name": "x", "file_size": 1}).status_code == 404


def test_a_recording_streams_from_the_assembled_file_to_da(client, fake, tmp_path, monkeypatch):
    monkeypatch.setenv("DA_KB_UPLOAD_DIR", str(tmp_path))
    app_mod.get_settings.cache_clear()
    video = bytes(range(256)) * 40  # synthetic bytes standing in for a recording
    digest = hashlib.sha256(video).hexdigest()
    body = {"kb_id": "da_k1", "file_name": "培训录像.mp4", "file_size": len(video), "sha256": digest}
    begin = client.post("/v1/uploads", json=body).json()
    client.put(f"/v1/uploads/{begin['upload_id']}/parts/0", content=video)
    assert client.post(f"/v1/uploads/{begin['upload_id']}/complete").status_code == 201
    name, content = _file_part(_uploads(fake)[-1]["raw"])
    assert name == "培训录像.mp4" and content == video
    # the session and its assembled copy are gone once DA took the file
    assert not any(tmp_path.iterdir())
    # a file that does not match its checksum never reaches DA
    sent = len(_uploads(fake))
    begin = client.post("/v1/uploads", json={**body, "sha256": "0" * 64}).json()
    client.put(f"/v1/uploads/{begin['upload_id']}/parts/0", content=video)
    r = client.post(f"/v1/uploads/{begin['upload_id']}/complete")
    assert r.status_code == 400 and r.json()["error"]["code"] == "checksum_mismatch"
    assert len(_uploads(fake)) == sent


# ---- ids never steer the upstream URL ----------------------------------------------


def test_ids_that_were_never_issued_do_not_reach_da(client, fake):
    for path in ("/v1/kbs/da_..", "/v1/kbs/da_a%3Fb", "/v1/documents/da_%2E%2E/content", "/v1/documents/da_a%2Cb"):
        assert client.get(path).status_code == 404, path
    assert fake.calls == []


def test_page_ids_from_da_are_encoded(monkeypatch):
    fake = FakeDa()
    sent: list[bytes] = []

    def odd_page(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.raw_path)
        if request.url.path == "/api/knowledge/k1/expand" and json.loads(request.content)["level"] == "L1":
            return httpx.Response(200, json={"content": "x", "level": "L1", "pageId": "../../../k2"})
        return fake(request)

    with _client(odd_page, monkeypatch) as c:
        c.get("/v1/kbs/da_k1/documents")
        c.get("/v1/documents/da_d1/content", params={"level": "L1"})
    assert b"/api/knowledge/k2" not in sent
    assert b"/api/knowledge/kbs/k1/pages/..%2F..%2F..%2Fk2" in sent


# ---- search ------------------------------------------------------------------------


def test_min_score_does_not_filter_on_the_fusion_score(client):
    items = client.post("/v1/search", json={"query": "出口压力", "top_k": 5, "min_score": 0.2}).json()["items"]
    assert len(items) == 2 and {i["relevance"] for i in items} == {None}


# ---- lookups -------------------------------------------------------------------------


def test_grep_lists_each_knowledge_base_once(client, fake):
    fake.docs = [{**fake.docs[0], "id": f"d{i}", "filename": f"f{i}.md"} for i in range(40)]
    assert client.post("/v1/grep", json={"pattern": "出口压力", "kb_ids": ["da_k1"]}).json()["total_documents"] == 40
    assert len([c for c in fake.calls if c[1] == "/kbs/k1/documents"]) == 1


def test_readers_check_one_document_not_the_whole_list(client, fake):
    client.get("/v1/kbs/da_k1/documents")
    before = len([c for c in fake.calls if c[1] == "/kbs/k1/documents"])
    client.get("/v1/documents/da_d1/structure")
    client.get("/v1/documents/da_d1/chunks")
    assert len([c for c in fake.calls if c[1] == "/kbs/k1/documents"]) == before
    fake.docs = fake.docs[1:]
    assert client.get("/v1/documents/da_d1/structure").status_code == 404


def test_split_chunks_line_numbers_match_a_full_count():
    text = "\n".join(f"第 {i} 行" + "。" * (i % 50) for i in range(2000))
    for line, first, _ in split_chunks(text, size=300):
        assert line == text.count("\n", 0, first) + 1


def test_search_keeps_only_the_requested_knowledge_bases(client):
    data = client.post("/v1/search", json={"query": "出口压力", "kb_ids": ["da_k1"], "top_k": 5}).json()
    assert {h["kb_id"] for h in data["items"]} == {"da_k1"}


# ---- uploads: names DA can store, text as UTF-8 ---------------------------------------


def _file_part(raw: bytes) -> tuple[str, bytes]:
    """(file name, content) of the multipart ``file`` field sent to DA."""

    found = re.search(rb'name="file"; filename="([^"]*)"\r\n(?:[^\r\n]+\r\n)*\r\n(.*?)\r\n--', raw, re.S)
    return found.group(1).decode(), found.group(2)


def _uploads(fake: FakeDa) -> list[dict]:
    return [c[2] for c in fake.calls if c[1] == "/kbs/k1/upload"]


@pytest.mark.parametrize("converter", [False, True])
def test_personal_mineru_formats_are_separate_from_deployment(client, monkeypatch, converter):
    monkeypatch.setattr(office.shutil, "which", lambda name: name if converter else None)
    caps = client.get("/v1/capabilities").json()
    types = set(caps["personal_mineru_file_types"])
    assert {"docx", "pptx", "pdf", "png"} <= types
    assert types.intersection({"doc", "ppt"}) == ({"doc", "ppt"} if converter else set())
    assert not types.intersection(caps["file_types"])


@pytest.mark.parametrize(("name", "chunked"), [("demo.DOCX", False), ("demo.pptx", True),
                                             ("demo.doc", True), ("demo.PPT", False)])
def test_office_uses_personal_pipeline_and_forwards_markdown(client, fake, tmp_path, monkeypatch, name, chunked):
    monkeypatch.setenv("DA_KB_UPLOAD_DIR", str(tmp_path))
    app_mod.get_settings.cache_clear()
    personal = {"mineru": {"enabled": True, "mode": "vlm", "api_url": "https://mineru.example.org"},
                "options": {"parse_pdf": False, "parse_images": False}}
    form = {"personal_parsers": json.dumps(personal)}
    legacy = Path(name).suffix.lower() in {".doc", ".ppt"}
    expected = name.lower() + "x" if legacy else name

    async def convert(filename, content):
        assert legacy and filename == name and content == b"office"
        return expected, b"converted"

    def parse(request):
        assert request.url.host == "mineru.example.org"
        if request.url.path == "/tasks":
            assert b'name="backend"\r\n\r\npipeline' in request.content
            assert f'filename="{expected}"'.encode() in request.content
            assert (b"converted" if legacy else b"office") in request.content
            return httpx.Response(200, json={"task_id": "demo"})
        if request.url.path == "/tasks/demo":
            return httpx.Response(200, json={"status": "done"})
        assert request.url.path == "/tasks/demo/result"
        return httpx.Response(200, json={"md_content": "# Extracted text"})

    monkeypatch.setattr(office, "convert", convert)
    monkeypatch.setattr(mineru_client, "_transport", httpx.MockTransport(parse))
    if chunked:
        begin = client.post("/v1/uploads", json={"kb_id": "da_k1", "file_name": name, "file_size": 6}).json()
        upload_id = begin["upload_id"]
        client.put(f"/v1/uploads/{upload_id}/parts/0", content=b"office").raise_for_status()
        response = client.post(f"/v1/uploads/{upload_id}/complete", data=form)
    else:
        response = client.post("/v1/kbs/da_k1/documents", files={"file": (name, b"office")}, data=form)
    assert response.status_code == 201
    assert _file_part(_uploads(fake)[-1]["raw"]) == (name + ".md", b"# Extracted text")


def test_personal_office_with_no_converter_does_not_fall_back_to_da(client, fake, monkeypatch):
    monkeypatch.setattr(office.shutil, "which", lambda name: None)
    config = {"mineru": {"enabled": True, "mode": "pipeline", "api_url": "https://mineru.example.org"}}
    response = client.post("/v1/kbs/da_k1/documents", files={"file": ("demo.doc", b"office")},
                           data={"personal_parsers": json.dumps(config)})
    assert response.status_code == 422 and response.json()["error"]["code"] == "converter_unavailable"
    assert not _uploads(fake)


async def test_empty_legacy_office_fails_before_conversion(monkeypatch):
    monkeypatch.setattr(office.shutil, "which", lambda name: name)
    with pytest.raises(ProviderError) as failure:
        await office.convert("empty.doc", b"")
    assert failure.value.status == 422 and failure.value.code == "conversion_failed"


@pytest.mark.parametrize("exit_code", [0, 1])
async def test_office_conversion_requires_output_and_cleans_workspace(monkeypatch, exit_code):
    workspaces = []

    async def start(*args, **options):
        directory = Path(options["cwd"])
        workspaces.append(directory)
        assert (directory / "source.ppt").read_bytes() == b"slides"
        assert "demo.ppt" not in args and "pptx" in args
        assert options["env"]["HOME"] == str(directory)
        return AsyncMock(returncode=exit_code)

    monkeypatch.setattr(office.shutil, "which", lambda name: name)
    monkeypatch.setattr(office.asyncio, "create_subprocess_exec", start)
    with pytest.raises(ProviderError) as failure:
        await office.convert("demo.ppt", b"slides")
    assert failure.value.code == "conversion_failed"
    assert len(workspaces) == 1 and not workspaces[0].exists()


@pytest.mark.parametrize("extension", ["pdf", "png"])
async def test_office_override_does_not_change_other_mineru_modes(extension, monkeypatch):
    parse = AsyncMock(return_value=ParseResult(markdown="demo", engine="mineru"))
    monkeypatch.setattr(mineru_client, "parse_document", parse)
    config = {"mineru": {"enabled": True, "api_url": "https://mineru.example.org", "mode": "vlm"}}
    await personal_parsers.parse_upload(f"sample.{extension}", b"demo", json.dumps(config))
    assert parse.await_args.args[2].backend == "vlm-auto-engine"
    assert parse.await_args.kwargs["with_pages"] == (extension == "pdf")


@pytest.mark.parametrize(("name", "enabled"), [("demo.docx", False), ("demo.ppt", False), ("demo.xlsx", True)])
def test_disabled_or_native_office_keeps_original_upload(client, fake, name, enabled):
    config = {"mineru": {"enabled": enabled, "mode": "pipeline", "api_url": "https://mineru.example.org"}}
    response = client.post("/v1/kbs/da_k1/documents", files={"file": (name, b"demo")},
                           data={"personal_parsers": json.dumps(config)})
    assert response.status_code == 201
    assert _file_part(_uploads(fake)[-1]["raw"]) == (name, b"demo")


def test_long_file_names_keep_up_to_255_characters(client, fake):
    # the platform stores the file under a short name of its own and keeps the full name
    name = "超长文件名_" + "储能电池运维知识" * 24 + ".md"  # 200 characters, about 600 bytes
    r = client.post("/v1/kbs/da_k1/documents", files={"file": (name, "标记 SAMPLE-LONG-0001".encode())})
    assert r.status_code == 201
    sent, content = _file_part(_uploads(fake)[-1]["raw"])
    assert sent == name
    assert content == "标记 SAMPLE-LONG-0001".encode()
    longer = "超长文件名_" + "储能电池运维知识" * 40 + ".md"
    client.post("/v1/kbs/da_k1/documents", files={"file": (longer, b"x")})
    sent = _file_part(_uploads(fake)[-1]["raw"])[0]
    assert len(sent) <= 255 and sent.startswith("超长文件名_储能") and sent.endswith("….md")
    # text documents are named after their title
    client.post("/v1/kbs/da_k1/documents/text", json={"title": "巡检记录" * 80, "text": "正文"})
    sent = _file_part(_uploads(fake)[-1]["raw"])[0]
    assert len(sent) <= 255 and sent.endswith(".md")
    # names that fit are left alone
    client.post("/v1/kbs/da_k1/documents", files={"file": ("泵房规程.md", b"# x")})
    assert _file_part(_uploads(fake)[-1]["raw"])[0] == "泵房规程.md"


def test_too_long_folder_names_are_refused_readably(client, fake):
    r = client.post(
        "/v1/kbs/da_k1/documents", files={"file": ("a.md", b"# a")}, data={"folder_path": "手册/" + "层" * 100}
    )
    assert r.status_code == 400 and "文件夹名称过长" in r.json()["error"]["message"]
    assert _uploads(fake) == []


def test_text_files_reach_da_as_utf8(client, fake):
    gb18030 = "GB18030 编码测试\n生僻字：𠀀𪚥龘；标记 SAMPLE-GB-0001。\n"
    utf16 = "UTF-16 编码测试，标记 SAMPLE-U16-0001。"
    gbk = "采购价格联动会议纪要（合成样例）：基准价上调，联动系数不变。"
    for name, data, text in (
        ("c15.txt", gb18030.encode("gb18030"), gb18030),
        ("c17.txt", utf16.encode("utf-16-le"), utf16),
        ("a15.md", gbk.encode("gbk"), gbk),
    ):
        assert client.post("/v1/kbs/da_k1/documents", files={"file": (name, data)}).status_code == 201, name
        assert _file_part(_uploads(fake)[-1]["raw"])[1] == text.encode("utf-8"), name
    bom_csv = "\ufeff日期,指标,数值\n2026-01-01,样例,1\n".encode("utf-8")
    client.post("/v1/kbs/da_k1/documents", files={"file": ("c16.csv", bom_csv)})
    assert _file_part(_uploads(fake)[-1]["raw"])[1] == bom_csv


def test_text_of_unknown_encoding_is_refused_not_garbled(client, fake, tmp_path, monkeypatch):
    r = client.post("/v1/kbs/da_k1/documents", files={"file": ("x.txt", bytes(range(256)) * 4)})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_encoding"
    # chunked uploads go the same way
    monkeypatch.setenv("DA_KB_UPLOAD_DIR", str(tmp_path))
    app_mod.get_settings.cache_clear()
    data = "分块上传的 GBK 文本".encode("gbk")
    begin = client.post("/v1/uploads", json={"kb_id": "da_k1", "file_name": "y.txt", "file_size": len(data)}).json()
    client.put(f"/v1/uploads/{begin['upload_id']}/parts/0", content=data)
    assert client.post(f"/v1/uploads/{begin['upload_id']}/complete").status_code == 201
    assert [_file_part(u["raw"])[1] for u in _uploads(fake)] == ["分块上传的 GBK 文本".encode("utf-8")]


def test_search_keeps_one_whole_page_hit_per_document():
    from da_kb_adapter.mapping import distinct_hits

    hits = [
        {"doc_id": "da_a05", "anchor_id": None, "page_type": "structure_md"},
        {"doc_id": "da_a05", "anchor_id": None, "page_type": "fulltext"},
        {"doc_id": "da_a05", "anchor_id": None, "page_type": "abstract"},
        {"doc_id": "da_a04", "anchor_id": None, "page_type": "structure_md"},
        {"doc_id": "da_a05", "anchor_id": "da_a05:paragraph:2", "page_type": "structure_md"},
        {"doc_id": "da_a05", "anchor_id": "da_a05:paragraph:2", "page_type": "structure_md"},
    ]
    kept = distinct_hits(hits)
    assert [(h["doc_id"], h["anchor_id"], h["page_type"]) for h in kept] == [
        ("da_a05", None, "structure_md"),
        ("da_a04", None, "structure_md"),
        ("da_a05", "da_a05:paragraph:2", "structure_md"),
    ]


def test_search_drops_the_same_text_of_a_document_shown_twice():
    from da_kb_adapter.mapping import distinct_hits

    same = "第十二条 实施日期"
    hits = [
        {"doc_id": "da_a05", "anchor_id": "da_a05:paragraph:1", "content": same},
        {"doc_id": "da_a05", "anchor_id": None, "content": " 第十二条  实施日期 "},
        {"doc_id": "da_a04", "anchor_id": None, "content": same},
    ]
    assert [(h["doc_id"], h["anchor_id"]) for h in distinct_hits(hits)] == [
        ("da_a05", "da_a05:paragraph:1"),
        ("da_a04", None),
    ]


def test_search_puts_each_documents_best_hit_first():
    from da_kb_adapter.mapping import distinct_hits

    hits = [
        {"doc_id": "da_a05", "anchor_id": "da_a05:table:1", "content": "正文"},
        {"doc_id": "da_a05", "anchor_id": None, "content": "摘要甲"},
        {"doc_id": "da_a04", "anchor_id": "da_a04:paragraph:2", "content": "正文乙"},
        {"doc_id": "da_a04", "anchor_id": None, "content": "摘要乙"},
        {"doc_id": "da_a10", "anchor_id": None, "content": "摘要丙"},
    ]
    assert [h["content"] for h in distinct_hits(hits)] == ["正文", "正文乙", "摘要丙", "摘要甲", "摘要乙"]


# ---- v1.1: what is declared follows what the backend serves ---------------------------------------

CONTRACT_DIR = Path(__file__).resolve().parents[3] / "contracts" / "knowledge-provider" / "v1"
SECTION_9 = {
    "actions",
    "jobs",
    "views",
    "settings",
    "search.options",
    "evidence",
    "documents.file.range",
    "documents.export",
    "folders",
    "folders.delete",
}


def _probes(fake: FakeDa) -> int:
    return len([c for c in fake.calls if "adapter-probe" in c[1]])


def _platform(monkeypatch):
    return _client(FakeDa(platform=True), monkeypatch)


def test_capabilities_declare_what_da_serves(client):
    caps = client.get("/v1/capabilities").json()
    assert SECTION_9 | {"wiki.read"} <= set(caps["features"])
    assert [a["id"] for a in caps["actions"]] == [
        "process_pending",
        "regenerate_summaries",
        "reindex",
        "rebuild_embeddings",
        "preprocess",
        "regenerate_summary",
        "quality_audit",
    ]
    assert all(a["confirm"] for a in caps["actions"] if a["id"] in {"reindex", "rebuild_embeddings", "preprocess"})
    assert [v["id"] for v in caps["views"]] == ["doctags", "raw", "media_info", "quality_report", "timeline"]
    assert caps["tab_labels"] == {"summary": "摘要 L0", "content": "结构 L1", "file": "预览"}
    assert caps["hide_tabs"] == ["chunks", "info"]
    # media up to DA's own 500 MB; a recording streams through the adapter
    assert caps["limits"]["max_upload_mb"] == 500
    slots = {v["id"]: v.get("slot") for v in caps["views"]}
    assert slots["doctags"] == "content" and slots["media_info"] == "file" and slots["raw"] is None
    assert caps["export_formats"] == ["md", "json", "doctags", "manifest"]
    props = caps["settings_schema"]["properties"]
    assert set(props) == {"models", "providers", "processing", "pipelines", "docling", "mineru", "vlm"}
    assert props["models"]["properties"]["main"]["enum"] == ["", "main-llm", "emb"]
    assert "重新生成向量" in props["models"]["properties"]["embedding"]["description"]
    assert props["providers"]["properties"]["main-llm"]["properties"]["api_key"]["x-secret"] is True
    # a choice only where DA has more than one pipeline
    assert list(props["pipelines"]["properties"]) == ["pdf"]
    assert set(caps["search_options_schema"]["properties"]) == {"mode", "levels"}


def test_capabilities_match_the_contract_schema(monkeypatch):
    jsonschema = pytest.importorskip("jsonschema")
    if not (CONTRACT_DIR / "capabilities.schema.json").exists():
        pytest.skip("the contract is not next to the tests")
    schema = json.loads((CONTRACT_DIR / "capabilities.schema.json").read_text(encoding="utf-8"))
    for fake in (FakeDa(), FakeDa(platform=True)):
        with _client(fake, monkeypatch) as c:
            jsonschema.validate(c.get("/v1/capabilities").json(), schema)


def test_platform_without_da_ts_routes_drops_those_features(monkeypatch):
    with _platform(monkeypatch) as c:
        caps = c.get("/v1/capabilities").json()
        assert "settings" not in caps["features"] and caps["settings_schema"] is None
        assert [a["id"] for a in caps["actions"]] == ["process_pending", "reindex", "rebuild_embeddings"]
        assert [v["id"] for v in caps["views"]] == ["doctags", "raw", "media_info", "timeline"]
        # the platform cannot export; markdown still comes from the L1 text
        assert caps["export_formats"] == ["md"]
        assert {"wiki.read", "jobs", "evidence", "folders.delete", "documents.file.range"} <= set(caps["features"])
        # what is not declared answers 501, it does not fail later
        for method, path in (
            ("POST", "/v1/kbs/da_k1/actions/preprocess"),
            ("GET", "/v1/settings"),
            ("PUT", "/v1/settings"),
            ("GET", "/v1/kbs/da_k1/views/quality_report"),
            ("POST", "/v1/documents/da_d1/actions/quality_audit"),
            ("GET", "/v1/documents/da_d1/export/json"),
        ):
            r = c.request(method, path, json={})
            assert r.status_code == 501 and r.json()["error"]["code"] == "unsupported", path
        r = c.get("/v1/documents/da_d1/export/md")
        assert r.status_code == 200 and r.text == FULLTEXT


def test_routes_are_probed_once_and_again_after_a_while(client, fake, monkeypatch):
    client.get("/v1/capabilities")
    first = _probes(fake)
    assert first > 0
    client.get("/v1/capabilities")
    client.get("/v1/kbs/da_k1/folders")
    assert _probes(fake) == first
    monkeypatch.setattr(app_mod, "ROUTES_TTL_S", 0.0)
    client.get("/v1/capabilities")
    assert _probes(fake) == 2 * first


def test_an_outage_hides_nothing_it_knew_and_is_probed_again(client, fake, monkeypatch):
    fake.extras.down = True
    # nothing known yet: only the core features, and nothing is cached
    caps = client.get("/v1/capabilities")
    assert caps.status_code == 200 and "actions" not in caps.json()["features"]
    fake.extras.down = False
    assert "actions" in client.get("/v1/capabilities").json()["features"]
    # once known, an outage keeps the last answer
    monkeypatch.setattr(app_mod, "ROUTES_TTL_S", 0.0)
    fake.extras.down = True
    assert "actions" in client.get("/v1/capabilities").json()["features"]


def test_probe_answers_are_read_strictly():
    from da_kb_adapter.offering import served

    js = "application/json"
    assert served(404, js, '{"error": "Knowledge base not found"}') is True
    assert served(404, js, '{"error": "Not found"}') is False
    assert served(404, "text/plain", "404 Not Found") is False
    assert served(501, js, '{"error": "本期未迁移到知识服务", "notMigrated": true}') is False
    assert served(200, "text/html", "<html></html>") is False
    assert served(200, js, "{}") is True and served(405, "", "") is True
    assert served(503, js, "{}") is None


# ---- folders and the original file -----------------------------------------------------------


def test_folders_are_derived_and_filter_the_list(client, fake):
    fake.docs = [
        {**fake.docs[0], "id": "a1", "folder_path": "规程/泵房"},
        {**fake.docs[0], "id": "a2", "folder_path": "规程", "status": "uploaded", "filename": "表.xlsx"},
        {**fake.docs[0], "id": "a3", "folder_path": ""},
    ]
    fake.docs[0]["created_at"] = "2026-01-03T01:00:00+08:00"
    fake.docs[1]["created_at"] = "2026-01-02T18:00:00Z"
    items = client.get("/v1/kbs/da_k1/folders").json()["items"]
    assert [item["first_uploaded_at"] for item in items] == ["2026-01-02T17:00:00.000000+00:00"] * 2
    assert [(i["path"], i["documents"]) for i in items] == [("规程", 2), ("规程/泵房", 1)]
    assert {k: items[0][k] for k in ("completed", "processing", "queued", "failed", "cancelled")} == {
        "completed": 1,
        "processing": 1,
        "queued": 1,
        "failed": 0,
        "cancelled": 0,
    }
    assert items[0]["file_types"] == {"md": 1, "xlsx": 1}
    listed = client.get("/v1/kbs/da_k1/documents", params={"folder": "/规程/"}).json()
    assert listed["total"] == 2 and {d["id"] for d in listed["items"]} == {"da_a1", "da_a2"}
    assert client.get("/v1/kbs/da_k1/documents", params={"folder": "规程/泵房"}).json()["total"] == 1
    # only the folder itself, or only the top level
    level = client.get("/v1/kbs/da_k1/documents", params={"folder": "规程", "recursive": "false"}).json()
    assert [d["id"] for d in level["items"]] == ["da_a2"]
    top = client.get("/v1/kbs/da_k1/documents", params={"recursive": "false"}).json()
    assert [d["id"] for d in top["items"]] == ["da_a3"]


def test_folder_delete_goes_to_da_after_checking_the_path(client, fake):
    fake.docs = [{**fake.docs[0], "id": "a1", "folder_path": "规程/泵房"}]
    assert client.delete("/v1/kbs/da_k1/folders", params={"path": "规程"}).status_code == 204
    (call,) = [c for c in fake.calls if c[1] == "/kbs/k1/folder"]
    assert call[0] == "DELETE" and call[2]["params"] == {"path": "规程"}
    assert client.delete("/v1/kbs/da_k1/folders", params={"path": "规程/../.."}).status_code == 400
    assert client.delete("/v1/kbs/da_k1/folders", params={"path": "/"}).status_code == 400
    assert client.delete("/v1/kbs/da_k1/folders", params={"path": "别处"}).status_code == 404
    assert len([c for c in fake.calls if c[1] == "/kbs/k1/folder"]) == 1


def test_file_ranges_are_clamped_to_the_file(client, fake):
    r = client.get("/v1/documents/da_d1/file", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206 and r.content == bytes([2, 3, 4, 5])
    assert r.headers["content-range"] == "bytes 2-5/120" and r.headers["accept-ranges"] == "bytes"
    # an end past the file is cut to its last byte before DA sees it
    r = client.get("/v1/documents/da_d1/file", headers={"Range": "bytes=100-999"})
    assert r.headers["content-range"] == "bytes 100-119/120" and len(r.content) == 20
    assert fake.calls[-1][2]["headers"]["range"] == "bytes=100-119"
    r = client.get("/v1/documents/da_d1/file", headers={"Range": "bytes=-10"})
    assert r.headers["content-range"] == "bytes 110-119/120"
    r = client.get("/v1/documents/da_d1/file", headers={"Range": "bytes=500-"})
    assert r.status_code == 416 and r.headers["content-range"] == "bytes */120"
    whole = client.get("/v1/documents/da_d1/file")
    assert whole.status_code == 200 and whole.headers["accept-ranges"] == "bytes" and len(whole.content) == 120


# ---- search options ------------------------------------------------------------------------


def test_search_options_use_da_levels_and_mode(client, fake):
    body = {"query": "命中", "kb_ids": ["da_k1"], "options": {"mode": "keyword", "levels": {"L0": True, "L1": False}}}
    items = client.post("/v1/search", json=body).json()["items"]
    params = [c for c in fake.calls if c[1] == "/search"][-1][2]["params"]
    assert params["levels"] == "L0,L2" and params["mode"] == "keyword" and params["kbIds"] == "k1"
    # one list by score; the abstract keeps its summary type
    assert [(h["chunk_type"], h["anchor_id"]) for h in items] == [("text", "da_d1:paragraph:1"), ("summary", None)]
    assert items[0]["content"] == "全文命中" and items[0]["level"] == "L2" and items[0]["page_type"] == "fulltext"


def test_search_with_the_default_options_stays_a_fusion_search(client, fake):
    defaults = {"mode": "hybrid", "levels": {"L0": True, "L1": True, "L2": True}}
    client.post("/v1/search", json={"query": "出口压力", "options": defaults})
    params = [c for c in fake.calls if c[1] == "/search"][-1][2]["params"]
    assert "levels" not in params and "mode" not in params


# ---- actions and jobs --------------------------------------------------------------------------


def _job(client, job_id: str, **params) -> dict:
    return client.get(f"/v1/jobs/{job_id}", params=params).json()


def test_queue_actions_are_jobs_read_back_from_document_statuses(client, fake):
    job = client.post("/v1/kbs/da_k1/actions/process_pending", json={"params": {}}).json()["job"]
    assert re.fullmatch(r"da_process_pending\.k1\.\d+", job["id"])
    assert job["kb_id"] == "da_k1" and job["action"] == "process_pending" and not job["cancellable"]
    # d2 failed before: DA queued it again and has not picked it up
    assert job["status"] == "queued" and job["progress"] == 0
    fake.docs[1] = {**fake.docs[1], "status": "parsing", "updated_at": "2026-01-02T00:00:05Z"}
    running = _job(client, job["id"])
    assert running["status"] == "running"
    fake.docs[1] = {**fake.docs[1], "status": "ready", "updated_at": "2026-01-02T00:01:00Z"}
    done = _job(client, job["id"])
    assert done["status"] == "completed" and done["progress"] == 1.0 and done["finished_at"] == "2026-01-02T00:01:00Z"
    assert client.post(f"/v1/jobs/{job['id']}/cancel").json()["error"]["code"] == "not_cancellable"


def test_job_ids_hold_their_state_across_a_restart(fake, monkeypatch):
    with _client(fake, monkeypatch) as c:
        job = c.post("/v1/kbs/da_k1/actions/reindex").json()["job"]
        assert job["status"] == "queued"
    fake.docs[0] = {**fake.docs[0], "updated_at": "2026-01-02T00:03:00Z"}
    with _client(fake, monkeypatch) as fresh:
        again = _job(fresh, job["id"])
        assert again["status"] == "completed" and again["message"] == "已处理 1 篇"
        listed = fresh.get("/v1/kbs/da_k1/jobs").json()["items"]
        assert job["id"] not in [j["id"] for j in listed]


def _settle(client, job_id: str) -> dict:
    for _ in range(100):
        job = _job(client, job_id)
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not finish")


def test_request_actions_run_in_the_background_with_a_report(client, fake):
    assert client.get("/v1/kbs/da_k1/documents").json()["items"][0]["summary"] == "泵房规程摘要"
    job = client.post("/v1/kbs/da_k1/actions/regenerate_summaries").json()["job"]
    done = _settle(client, job["id"])
    assert done["status"] == "completed" and done["message"] == "重新生成 1 篇" and done["has_report"]
    report = _job(client, job["id"], report="true")["report"]
    assert report["media_type"] == "application/json"
    assert report["content"]["items"] == [
        {"文档": "泵房规程.md", "结果": "已重新生成"},
        {"文档": "坏.pdf", "结果": "未处理完"},
    ]
    # the summary cache does not hold on to the old abstract
    assert client.get("/v1/kbs/da_k1/documents").json()["items"][0]["summary"] == "补全后的摘要"
    rebuilt = _settle(client, client.post("/v1/kbs/da_k1/actions/rebuild_embeddings").json()["job"]["id"])
    assert rebuilt["status"] == "completed" and "emb" in rebuilt["message"]
    listed = client.get("/v1/kbs/da_k1/jobs").json()["items"]
    assert {j["action"] for j in listed} == {"regenerate_summaries", "rebuild_embeddings"}
    assert [j["id"] for j in client.get("/v1/kbs/da_k1/jobs", params={"status": "failed"}).json()["items"]] == []


def test_a_request_job_from_before_a_restart_reports_an_unknown_outcome(client):
    job = _job(client, "da_rebuild_embeddings.k1.1767225600000")
    assert job["status"] == "failed" and "重启" in job["message"]


def test_preprocess_runs_cancels_and_reports(client, fake):
    job = client.post("/v1/kbs/da_k1/actions/preprocess").json()["job"]
    assert job["status"] == "queued"
    fake.extras.pre_status = {"running": True, "startedAt": "2026-01-02T00:00:00Z", "currentActivity": "合并跨页表格"}
    running = _job(client, job["id"])
    assert running["status"] == "running" and running["cancellable"] and running["message"] == "合并跨页表格"
    # DA refuses a second run while one is going
    assert client.post("/v1/kbs/da_k1/actions/preprocess").status_code == 409
    cancelled = client.post(f"/v1/jobs/{job['id']}/cancel").json()
    assert cancelled["status"] == "cancelled" and not cancelled["cancellable"]
    assert [c for c in fake.calls if c[1] == "/kbs/k1/preprocess/cancel"]
    # a later run that finished leaves a report
    fake.extras.pre_status = {
        "running": False,
        "lastStatus": "success",
        "lastPreprocessedAt": "2026-01-03T00:00:00Z",
        "lastReport": {"content": "# 预处理报告"},
    }
    fake.extras.report_md = "# 预处理报告\n\n合并了 2 张表"
    fake.extras.now = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
    second = client.post("/v1/kbs/da_k1/actions/preprocess").json()["job"]
    assert second["status"] == "completed" and second["has_report"]
    assert _job(client, second["id"], report="true")["report"] == {
        "media_type": "text/markdown",
        "content": "# 预处理报告\n\n合并了 2 张表",
    }


def test_jobs_list_shows_preprocess_runs_started_in_da_itself(client, fake):
    fake.extras.pre_status = {"running": True, "startedAt": "2026-01-02T03:00:00Z", "currentActivity": None}
    (job,) = client.get("/v1/kbs/da_k1/jobs").json()["items"]
    assert job["action"] == "preprocess" and job["status"] == "running" and job["started_at"] == "2026-01-02T03:00:00Z"


def test_undeclared_actions_and_scopes_are_unsupported(client, fake):
    for path in (
        "/v1/kbs/da_k1/actions/regenerate_summary",
        "/v1/documents/da_d1/actions/reindex",
        "/v1/kbs/da_k1/actions/drop_all",
        "/v1/kbs/da_k1/actions/Bad-Id",
    ):
        r = client.post(path, json={})
        assert r.status_code == 501 and r.json()["error"]["code"] == "unsupported", path
    assert client.post("/v1/documents/da_d1/actions/quality_audit", json={"params": "x"}).status_code == 400


def test_document_actions_answer_with_their_result(client, fake):
    r = client.post("/v1/documents/da_d1/actions/regenerate_summary", json={"params": {}}).json()
    assert r == {"result": "重新生成的摘要"}
    audit = client.post("/v1/documents/da_d1/actions/quality_audit", json={"params": {"re_extract": True}}).json()
    assert audit["result"]["评分"] == 62 and audit["result"]["已重新提取"] is True
    assert [c for c in fake.calls if c[1] == "/kbs/k1/documents/d1/quality-audit"][-1][2]["params"] == {
        "reExtract": "true"
    }


def test_job_ids_never_reach_da_unchecked(client, fake):
    for job_id in ("da_nope", "da_reindex.k1.abc", "nope_reindex.k1.1", "da_drop.k1.1", "da_reindex..1"):
        assert client.get(f"/v1/jobs/{job_id}").status_code == 404, job_id
    assert client.get("/v1/jobs/da_reindex.k1%2Fx.1").status_code == 404


# ---- views ---------------------------------------------------------------------------------------


def test_the_doctags_view_is_offered_only_for_a_document_with_a_doctags_page(client, fake):
    # without a DocTags page DA hands back its Markdown page: no DT for this document
    assert client.get("/v1/documents/da_d1/views/doctags").status_code == 404
    fake.extras.doctags = "[p](speaker=S1;time=00:00-00:05) 出口压力偏低"
    r = client.get("/v1/documents/da_d1/views/doctags")
    assert r.status_code == 200 and r.json() == {"text": fake.extras.doctags}
    asked = [c[2]["body"] for c in fake.calls if c[1] == "/k1/expand" and c[2]["body"].get("format") == "dt"]
    assert asked and asked[-1]["level"] == "L1"
    # the views DA used to show beside it are gone
    for gone in ("l1", "overview", "structure_map", "media"):
        assert client.get(f"/v1/documents/da_d1/views/{gone}").status_code == 501, gone


def test_the_raw_view_prefers_the_parser_json_and_says_when_it_falls_back(client, fake):
    assert client.get("/v1/documents/da_d1/views/raw").status_code == 404
    fake.extras.l2 = ('{"pages":[{"page":1,"blocks":[{"type":"text","text":"出口压力"}]}]}', "raw_json")
    raw = client.get("/v1/documents/da_d1/views/raw").json()
    assert "label" not in raw and raw["text"].startswith('{\n  "pages": [') and "出口压力" in raw["text"]
    fake.extras.l2 = ("# 泵房规程\n\n出口压力不低于 0.3 MPa。", "fulltext")
    full = client.get("/v1/documents/da_d1/views/raw").json()
    assert full == {"text": "# 泵房规程\n\n出口压力不低于 0.3 MPa。", "label": "原始 L2 (Fulltext)"}


def test_the_raw_view_is_cut_where_da_cuts_an_expand():
    from da_kb_adapter.mapping import RAW_VIEW_MAX_CHARS, raw_view

    view = raw_view("x" * (RAW_VIEW_MAX_CHARS + 10), "fulltext")
    assert view["text"].startswith("x" * RAW_VIEW_MAX_CHARS)
    assert view["text"].endswith(f"共 {RAW_VIEW_MAX_CHARS + 10} 字符。]")
    # a backend that hands the parser JSON back parsed, not as text
    assert raw_view({"pages": [{"page": 1}]}, "raw_json") == {"text": json.dumps({"pages": [{"page": 1}]}, indent=2)}


def test_the_media_info_view_shows_an_images_description_and_ocr_text(monkeypatch):
    fake = FakeDa()
    fake.extras.raw = {"description": "白板上写着会议纪要", "ocrText": "会议纪要\n一、泵房巡检", "width": 1280,
                       "height": 720, "format": "png", "exif": {}}
    with _client(fake, monkeypatch) as c:
        # only for images
        assert c.get("/v1/documents/da_d1/views/media_info").status_code == 404
    fake.docs[0]["file_type"] = "png"
    with _client(fake, monkeypatch) as c:
        info = c.get("/v1/documents/da_d1/views/media_info").json()
        fake.extras.raw = {"description": ""}
        assert c.get("/v1/documents/da_d1/views/media_info").status_code == 404
    assert info == {"description": "白板上写着会议纪要", "ocr_text": "会议纪要\n一、泵房巡检", "width": 1280, "height": 720}


def test_pictures_held_as_base64_stay_out_of_the_text(monkeypatch):
    fake, client = _structured(monkeypatch)
    picture = "![](data:image/jpeg;base64," + "QUJD" * 20000 + ")"
    fake.extras.l1_text = STRUCTURED.replace("本规程适用于一号机组。", f"本规程适用于一号机组。{picture}")
    fake.extras.pages["p-md"]["content"] = fake.extras.l1_text
    with client as c:
        text = c.get("/v1/documents/da_d1/content", params={"level": "L1"}).text
        chunks = c.get("/v1/documents/da_d1/chunks").json()
    assert "base64" not in text and "本规程适用于一号机组。[图片]" in text
    # same lines as DA's text, so DA's anchors and line numbers still fit
    assert text.count("\n") == fake.extras.l1_text.count("\n")
    assert chunks["total"] == 1 and "base64" not in chunks["items"][0]["content"]


def test_the_doctags_of_a_parsed_document_sit_beside_its_structure_page(monkeypatch):
    fake, client = _structured(monkeypatch)
    fake.extras.doctags = "<doctag><title>泵房规程</title></doctag>"
    with client as c:
        assert c.get("/v1/documents/da_d1/content", params={"level": "L1"}).text == STRUCTURED
        assert c.get("/v1/documents/da_d1/views/doctags").json()["text"] == fake.extras.doctags


def test_kb_views(client, fake):
    assert client.get("/v1/kbs/da_k1/views/quality_report").status_code == 404
    fake.extras.audited = True
    rows = client.get("/v1/kbs/da_k1/views/quality_report").json()["items"]
    assert [(r["文档"], r["评分"], r["问题"]) for r in rows] == [("泵房规程.md", 62, "表格缺表头")]
    assert client.get("/v1/kbs/da_k1/views/timeline").status_code == 404
    fake.extras.events = [
        {
            "date": "2026-01-01",
            "title": "联锁停机",
            "description": "压力低于 0.3 MPa",
            "sourcePageId": "p-ov",
            "sourceTitle": "Overview: d1",
        }
    ]
    events = client.get("/v1/kbs/da_k1/views/timeline").json()["events"]
    assert events == [
        {"date": "2026-01-01", "title": "联锁停机", "description": "压力低于 0.3 MPa", "source": "泵房规程"}
    ]
    assert client.get("/v1/kbs/da_k1/views/overview").status_code == 501


# ---- backend settings -------------------------------------------------------------------------------


def test_settings_map_da_groups_and_mask_keys(client):
    values = client.get("/v1/settings").json()
    assert values["models"]["embedding"] == "emb" and values["models"]["vlm"] == ""
    assert values["providers"]["main-llm"]["api_key"] == "******" and values["providers"]["emb"]["api_key"] is None
    assert values["providers"]["emb"]["dimension"] == 1024 and "dimension" not in values["providers"]["main-llm"]
    assert values["processing"] == {"auto_process": True, "parsing_mode": "quality"}
    assert values["pipelines"] == {"pdf": "mineru"}
    assert values["vlm"]["timeout"] == 300 and values["mineru"]["api_url"] == "https://mineru.example.com"
    assert "layout_model" not in values["docling"]


def test_settings_put_writes_only_what_changed(client, fake):
    current = client.get("/v1/settings").json()
    patch = {
        **current,
        "models": {**current["models"], "summarizer": "emb"},
        "providers": {"main-llm": {**current["providers"]["main-llm"], "model": "qwen-max"}},
        "processing": {"auto_process": False, "parsing_mode": "quality"},
        "pipelines": {"pdf": "docling"},
        "docling": {**current["docling"], "parallelism": 8},
        "vlm": {**current["vlm"], "timeout": 60},
    }
    after = client.put("/v1/settings", json=patch).json()
    writes = dict(fake.extras.writes)
    assert set(writes) == {
        "/providers/main-llm",
        "/defaults",
        "/key/auto_process",
        "/pipeline-strategies",
        "/docling-config",
        "/vlm-config",
    }
    # an unchanged key goes back masked, so DA keeps it
    assert (
        writes["/providers/main-llm"]["apiKey"] == "••••••••abcd"
        and writes["/providers/main-llm"]["model"] == "qwen-max"
    )
    assert writes["/defaults"] == {"summarizer": "emb"} and writes["/key/auto_process"] == {"value": False}
    assert writes["/docling-config"] == {"parallelism": 8} and writes["/vlm-config"] == {"timeoutMs": 60000}
    assert [p["pipeline"] for p in writes["/pipeline-strategies"][0]["pipelines"]] == ["docling", "mineru"]
    assert after["pipelines"] == {"pdf": "docling"} and after["processing"]["auto_process"] is False
    assert after["providers"]["main-llm"]["api_key"] == "******"


def test_settings_secrets_can_be_replaced_or_cleared(client, fake):
    new_key = secrets.token_hex(8)
    client.put("/v1/settings", json={"providers": {"emb": {"api_key": new_key}}})
    assert fake.extras.writes[-1][1]["apiKey"] == new_key
    assert client.get("/v1/settings").json()["providers"]["emb"]["api_key"] == "******"
    client.put("/v1/settings", json={"providers": {"emb": {"api_key": ""}}})
    assert fake.extras.writes[-1][1]["apiKey"] == ""
    before = len(fake.extras.writes)
    client.put("/v1/settings", json={"providers": {"emb": {"api_key": "******"}}, "models": {"main": "main-llm"}})
    assert len(fake.extras.writes) == before


def test_settings_put_refuses_bad_values(client, fake):
    for patch in (
        {"nope": {}},
        {"docling": {"table_mode": "slow"}},
        {"docling": {"parallelism": "8"}},
        {"docling": {"parallelism": 99}},
        {"providers": {"ghost": {"model": "x"}}},
        {"models": {"main": "ghost"}},
        {"processing": {"auto_process": "no"}},
        ["x"],
    ):
        r = client.put("/v1/settings", json=patch)
        assert r.status_code == 400, patch
    assert fake.extras.writes == []


# ---- evidence ----------------------------------------------------------------------------------------


def test_evidence_from_a_da_anchor_with_page_and_box(client, fake):
    fake.extras.anchors["d1:paragraph:1"] = {
        "anchor": {
            "id": "d1:paragraph:1",
            "doc_id": "d1",
            "kb_id": "k1",
            "element_type": "paragraph",
            "page_number": 2,
            "line_start": 2,
            "content_preview": "每班记录出口压力。",
            "metadata": {"source": "mineru"},
        },
        "rawContext": {"type": "text", "bbox": [72, 140.5, 520, 188]},
    }
    ev = client.get("/v1/evidence/da_d1:paragraph:1").json()
    assert ev["doc_id"] == "da_d1" and ev["kb_id"] == "da_k1" and ev["title"] == "泵房规程"
    assert ev["text"] == "每班记录出口压力。" and ev["section_title"] == "泵房规程"
    # DA's line of a paragraph is not trusted: the line comes from the text
    assert ev["locators"] == [{"page": 2, "bbox": [72.0, 140.5, 520.0, 188.0], "line_start": 5, "line_end": 5}]
    assert "联锁停机" in ev["context_before"]


def test_evidence_keeps_the_platform_page_number_of_a_mineru_anchor(client, fake):
    # the platform writes MinerU pages from 1: the first page stays page 1
    fake.extras.anchors["d1:paragraph:1"] = {
        "anchor": {
            "id": "d1:paragraph:1",
            "doc_id": "d1",
            "kb_id": "k1",
            "element_type": "paragraph",
            "page_number": 1,
            "content_preview": "每班记录出口压力。",
            "metadata": {"source": "mineru"},
        },
        "rawContext": {"type": "text", "bbox": [69, 61, 498, 75]},
    }
    ev = client.get("/v1/evidence/da_d1:paragraph:1").json()
    assert ev["locators"][0]["page"] == 1 and ev["locators"][0]["bbox"] == [69.0, 61.0, 498.0, 75.0]


def test_evidence_of_a_media_turn_has_its_time(client, fake):
    fake.extras.anchors["d1:turn:0"] = {
        "anchor": {
            "id": "d1:turn:0",
            "doc_id": "d1",
            "kb_id": "k1",
            "element_type": "turn",
            "page_number": 12,
            "content_preview": "每班记录出口压力。",
            "section_title": "说话人甲",
            "metadata": {"startTime": 12.5, "endTime": 20},
        }
    }
    ev = client.get("/v1/evidence/da_d1:turn:0").json()
    assert ev["locators"] == [{"time_start": 12.5, "time_end": 20, "line_start": 5, "line_end": 5}]
    assert ev["section_title"] == "说话人甲"


def test_evidence_falls_back_to_the_structure_anchors(client, fake):
    anchors = client.get("/v1/documents/da_d1/structure").json()["anchors"]
    paragraph = next(a for a in anchors if a["type"] == "paragraph")
    ev = client.get(f"/v1/evidence/{paragraph['id']}").json()
    assert (
        ev["text"].startswith(paragraph["preview"][:10]) and ev["locators"][0]["line_start"] == paragraph["line_start"]
    )


def test_evidence_of_unknown_or_foreign_anchors_is_not_found(client, fake):
    fake.extras.anchors["d1:paragraph:9"] = {"anchor": {"id": "d1:paragraph:9", "doc_id": "d7", "kb_id": "k2"}}
    for anchor in ("da_d1:paragraph:9", "da_d1:paragraph:99", "da_nope:paragraph:0", "x_d1:paragraph:0", "da_d1"):
        assert client.get(f"/v1/evidence/{anchor}").status_code == 404, anchor


# ---- export -----------------------------------------------------------------------------------------


def test_export_relays_da_and_names_the_file(monkeypatch):
    with _client(FakeDa(structured=True), monkeypatch) as c:
        r = c.get("/v1/documents/da_d1/export/md")
        assert r.status_code == 200 and r.text == "## 泵房规程\n\n结构化正文"
        assert "filename*=UTF-8''%E6%B3%B5%E6%88%BF%E8%A7%84%E7%A8%8B.md" in r.headers["content-disposition"]
        assert c.get("/v1/documents/da_d1/export/manifest").json()["docId"] == "d1"


def test_export_falls_back_to_l1_for_markdown_only(client):
    assert client.get("/v1/documents/da_d1/export/md").text == FULLTEXT
    r = client.get("/v1/documents/da_d1/export/json")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert client.get("/v1/documents/da_d1/export/pdf").status_code == 501


# ---- wiki --------------------------------------------------------------------------------------------


def test_wiki_lists_document_summaries_and_reports(client):
    status = client.get("/v1/kbs/da_k1/wiki/status").json()
    assert status["enabled"] and status["pages"] == {"summary": 1, "concept": 1}
    assert status["documents"] == {"completed": 1} and status["errors"] == []
    pages = client.get("/v1/kbs/da_k1/wiki/pages").json()
    assert pages["total"] == 2
    assert [(p["slug"], p["page_type"], p["title"], p["summary"]) for p in pages["items"]] == [
        ("summary/d1", "summary", "泵房规程", "泵房规程摘要"),
        ("report/r1", "concept", "泵房分析报告", ""),
    ]
    assert client.get("/v1/kbs/da_k1/wiki/pages", params={"type": "concept"}).json()["total"] == 1
    assert client.get("/v1/kbs/da_k1/wiki/pages", params={"q": "摘要"}).json()["items"][0]["slug"] == "summary/d1"


def test_wiki_pages_read_overview_and_reports(client, fake):
    fake.docs = [{**fake.docs[0], "folder_path": "/规程\\泵房/"}, *fake.docs[1:]]
    page = client.get("/v1/kbs/da_k1/wiki/page", params={"slug": "summary/d1"}).json()
    assert page["content"] == OVERVIEW and page["summary"] == "泵房规程摘要"
    assert page["sources"] == [
        {"id": "da_d1", "title": "泵房规程", "file_name": "泵房规程.md", "folder_path": "规程/泵房"}
    ]
    assert page["source_doc_ids"] == ["da_d1"] and page["revisions"] == [] and page["aliases"] == []
    report = client.get("/v1/kbs/da_k1/wiki/page", params={"slug": "report/r1"}).json()
    assert report["page_type"] == "concept" and report["summary"] == "出口压力偏低的原因分析。"
    assert report["source_doc_ids"] == ["da_d1"] and report["sources"][0]["folder_path"] == "规程/泵房"
    for slug in ("report/nope", "summary/d2", "entity/r1", "summary/../x", "index/x", "report/a/b"):
        assert client.get("/v1/kbs/da_k1/wiki/page", params={"slug": slug}).status_code == 404, slug


def test_platform_entities_and_links_come_through_the_wiki(monkeypatch):
    fake = FakeDa(platform=True)
    x = fake.extras
    x.graph_nodes += [
        {"id": "p-l1", "label": "Overview: d1", "type": "document"},
        {"id": "e1", "label": "循环泵", "type": "entity"},
        {"id": "e2", "label": "冷却塔", "type": "entity"},
    ]
    x.graph_edges = [
        {"source": "p-l1", "target": "e1", "type": "entity_ref"},
        {"source": "e1", "target": "e2", "type": "forward"},
    ]
    x.wiki_pages["p-l1"]["links"] = [{"sourcePageId": "p-l1", "targetPageId": "e1", "linkType": "entity_ref"}]
    x.wiki_pages["e1"] = {
        "id": "e1",
        "pageType": "entity",
        "title": "循环泵",
        "content": "# 循环泵\n\n类型: 设备",
        "links": [
            {"sourcePageId": "p-l1", "targetPageId": "e1", "linkType": "entity_ref"},
            {"sourcePageId": "e1", "targetPageId": "e2", "linkType": "forward"},
        ],
    }
    with _client(fake, monkeypatch) as c:
        status = c.get("/v1/kbs/da_k1/wiki/status").json()
        assert status["pages"] == {"summary": 1, "entity": 2, "concept": 1} and "partial" not in status
        entities = c.get("/v1/kbs/da_k1/wiki/pages", params={"type": "entity"}).json()
        assert [p["slug"] for p in entities["items"]] == ["entity/e2", "entity/e1"]
        page = c.get("/v1/kbs/da_k1/wiki/page", params={"slug": "entity/e1"}).json()
        assert page["page_type"] == "entity" and page["summary"] == "类型: 设备"
        assert [r["slug"] for r in page["linked_from"]] == ["summary/d1"] and [r["slug"] for r in page["links_to"]] == [
            "entity/e2"
        ]
        assert page["source_doc_ids"] == ["da_d1"]
        doc_page = c.get("/v1/kbs/da_k1/wiki/page", params={"slug": "summary/d1"}).json()
        assert [r["slug"] for r in doc_page["links_to"]] == ["entity/e1"]
        graph = c.get("/v1/kbs/da_k1/wiki/graph").json()
        assert {(e["source"], e["target"]) for e in graph["edges"]} == {
            ("summary/d1", "entity/e1"),
            ("entity/e1", "entity/e2"),
        }
        assert {n["slug"]: n["degree"] for n in graph["nodes"]}["entity/e1"] == 2
        # by link count, then slug
        assert [n["slug"] for n in graph["nodes"]] == ["entity/e1", "entity/e2", "summary/d1", "report/r1"]
        centered = c.get("/v1/kbs/da_k1/wiki/graph", params={"center": "entity/e2"}).json()
        # the centre, its neighbours, then the others by link count
        assert [n["slug"] for n in centered["nodes"]] == ["entity/e2", "entity/e1", "summary/d1", "report/r1"]
        assert [
            n["slug"]
            for n in c.get("/v1/kbs/da_k1/wiki/graph", params={"center": "entity/e2", "limit": 2}).json()["nodes"]
        ] == ["entity/e2", "entity/e1"]
        # the graph is walked once for the wiki tab, not once per request
        assert len([call for call in fake.calls if call[1] == "/api/reports/graph/k1"]) == 1
        hits = c.post("/v1/search", json={"query": "出口压力"}).json()["items"]
        assert any(h["chunk_type"] == "wiki_page" for h in hits)


def test_graph_keeps_every_document_entity_link(monkeypatch):
    fake = FakeDa(platform=True)
    fake.docs.append(
        {
            "id": "d3",
            "kb_id": "k1",
            "filename": "冷却塔手册.md",
            "status": "ready",
            "updated_at": "2026-01-01T00:00:00Z",
        }
    )
    x = fake.extras
    # hundreds of entities listed before the documents, as DA lists a large graph
    x.graph_nodes = [
        *({"id": f"e{i}", "label": f"实体{i}", "type": "entity"} for i in range(300)),
        {"id": "p-d3", "label": "冷却塔手册.md", "type": "document", "docId": "d3"},
        # an older platform build: one node per page, without its document
        {"id": "p-l1", "label": "Overview: d1", "type": "document"},
    ]
    x.graph_edges = [
        {"source": "p-l1" if i % 2 else "p-d3", "target": f"e{i}", "type": "entity_ref"} for i in range(300)
    ]
    with _client(fake, monkeypatch) as c:
        graph = c.get("/v1/kbs/da_k1/wiki/graph", params={"limit": 2000}).json()
    edges = {(e["source"], e["target"]) for e in graph["edges"]}
    assert len(edges) == 300 and {s for s, _ in edges} == {"summary/d1", "summary/d3"}
    assert {n["slug"]: n["degree"] for n in graph["nodes"]}["summary/d3"] == 150
    # only the node without its document is looked up
    assert [call[1] for call in fake.calls if call[1].startswith("/kbs/k1/pages/")] == ["/kbs/k1/pages/p-l1"]


def test_graph_view_orders_center_then_neighbours_then_other_pages():
    from da_kb_adapter.mapping import graph_view

    # titles in the opposite order of the slugs: ties go by slug
    nodes = {s: {"title": t, "page_type": "entity"} for s, t in zip("abcde", "zyxwv", strict=True)}
    # links in + out: a 3, b 2, c 1, d 1, e 1
    edges = [("a", "b"), ("b", "a"), ("c", "a"), ("d", "e"), ("e", "e")]
    overview = graph_view(nodes, edges, None, 4)
    assert [n["slug"] for n in overview["nodes"]] == ["a", "b", "c", "d"]
    assert [n["degree"] for n in overview["nodes"]] == [3, 2, 1, 1]
    centred = graph_view(nodes, edges, "e", 3)
    assert [n["slug"] for n in centred["nodes"]] == ["e", "d", "a"]
    assert centred["edges"] == [{"source": "d", "target": "e"}]
    assert [n["slug"] for n in graph_view(nodes, edges, "gone", 2)["nodes"]] == ["a", "b"]


def test_graph_centre_outside_das_capped_graph_brings_its_links(monkeypatch):
    fake = FakeDa(platform=True)
    x = fake.extras
    x.graph_truncated = True
    x.graph_nodes = [
        {"id": "p-l1", "label": "泵房规程.md", "type": "document", "docId": "d1"},
        {"id": "e1", "label": "循环泵", "type": "entity"},
        {"id": "e2", "label": "冷却塔", "type": "entity"},
    ]
    x.graph_edges = [
        {"source": "p-l1", "target": "e1", "type": "entity_ref"},
        {"source": "e1", "target": "e2", "type": "forward"},
    ]
    # e8 and e9 are beyond DA's node cap
    x.wiki_pages["p-l1"]["links"] = [
        {"sourcePageId": "p-l1", "targetPageId": "e1", "linkType": "entity_ref"},
        {"sourcePageId": "p-l1", "targetPageId": "e9", "linkType": "entity_ref"},
    ]
    x.wiki_pages["e9"] = {
        "id": "e9",
        "pageType": "entity",
        "title": "热交换器",
        "links": [
            {"sourcePageId": "p-l1", "targetPageId": "e9", "linkType": "entity_ref"},
            {"sourcePageId": "e9", "targetPageId": "e8", "linkType": "forward"},
        ],
    }
    x.pages["e8"] = {"pageType": "entity", "docId": None, "title": "板式换热器"}
    x.pages["e9"] = {"pageType": "entity", "docId": None, "title": "热交换器"}
    with _client(fake, monkeypatch) as c:
        graph = c.get("/v1/kbs/da_k1/wiki/graph", params={"center": "entity/e9", "limit": 4}).json()
        assert [(n["slug"], n["title"]) for n in graph["nodes"]] == [
            ("entity/e9", "热交换器"),
            ("summary/d1", "泵房规程"),
            ("entity/e8", "板式换热器"),
            ("entity/e1", "循环泵"),
        ]
        assert {(e["source"], e["target"]) for e in graph["edges"]} == {
            ("summary/d1", "entity/e9"),
            ("entity/e9", "entity/e8"),
            ("summary/d1", "entity/e1"),
        }
        doc = c.get("/v1/kbs/da_k1/wiki/graph", params={"center": "summary/d1", "limit": 3}).json()
        assert [n["slug"] for n in doc["nodes"]] == ["summary/d1", "entity/e1", "entity/e9"]
        # a centre DA does not know gives the overview
        unknown = c.get("/v1/kbs/da_k1/wiki/graph", params={"center": "entity/nope"}).json()
        assert [n["slug"] for n in unknown["nodes"]] == ["entity/e1", "entity/e2", "summary/d1", "report/r1"]


def test_a_fence_around_a_whole_page_is_taken_off():
    from da_kb_adapter.mapping import unfence

    for wrapped in (
        "```markdown\n# 概览\n\n正文\n```",
        "```md\n# 概览\n\n正文\n```",
        "```\n# 概览\n\n正文\n```",
        "\n```Markdown \n# 概览\n\n正文\n```\n",
    ):
        assert unfence(wrapped) == "# 概览\n\n正文", wrapped
    nested = '```markdown\n# 概览\n\n```json\n{"a": 1}\n```\n\n结论\n```'
    assert unfence(nested) == '# 概览\n\n```json\n{"a": 1}\n```\n\n结论'
    for kept in (
        "# 概览\n\n```python\nx = 1\n```",
        "```python\nx = 1\n```",
        "```markdown\n甲\n```\n\n乙\n\n```python\nx\n```",
        "```",
        "正文",
    ):
        assert unfence(kept) == kept, kept


def test_pages_das_model_fenced_whole_show_as_markdown_with_links(client, fake):
    x = fake.extras
    x.overview = "```markdown\n# 结构化概览\n\n循环泵出口压力偏低。\n```"
    x.abstract = "```md\n泵房规程摘要\n```"
    x.wiki_pages["p-l1"]["links"] = [{"sourcePageId": "p-l1", "targetPageId": "e1", "linkType": "entity_ref"}]
    x.wiki_pages["e1"] = {
        "id": "e1",
        "pageType": "entity",
        "title": "循环泵",
        "content": "```\n# 循环泵\n\n类型: 设备，见泵房规程\n```",
        "links": [{"sourcePageId": "p-l1", "targetPageId": "e1", "linkType": "entity_ref"}],
    }
    page = client.get("/v1/kbs/da_k1/wiki/page", params={"slug": "summary/d1"}).json()
    assert page["content"] == "# 结构化概览\n\n[[entity/e1|循环泵]]出口压力偏低。" and page["summary"] == "泵房规程摘要"
    entity = client.get("/v1/kbs/da_k1/wiki/page", params={"slug": "entity/e1"}).json()
    assert entity["content"] == "# 循环泵\n\n类型: 设备，见[[summary/d1|泵房规程]]"
    assert entity["summary"] == "类型: 设备，见泵房规程"
    assert client.get("/v1/kbs/da_k1/wiki/pages").json()["items"][0]["summary"] == "泵房规程摘要"
    assert client.get("/v1/documents/da_d1").json()["summary"] == "泵房规程摘要"
    assert client.get("/v1/documents/da_d1/content", params={"level": "L0"}).text == "泵房规程摘要"


def test_wiki_search_hits_are_not_merged_with_each_other():
    from da_kb_adapter.mapping import distinct_hits

    hits = [
        {"doc_id": None, "chunk_id": "da_e1", "anchor_id": None, "content": "循环泵"},
        {"doc_id": None, "chunk_id": "da_e2", "anchor_id": None, "content": "冷却塔"},
        {"doc_id": "da_d1", "chunk_id": "da_p", "anchor_id": None, "content": "正文"},
    ]
    assert [h["chunk_id"] for h in distinct_hits(hits)] == ["da_e1", "da_e2", "da_p"]


# ---- what DA keeps of a parsed PDF: anchors, docling JSON, DocTags ------------------------------------

STRUCTURED = (
    "## 示例换热站运行规程\n\n第一章 适用范围\n\n本规程适用于一号机组。\n\n"
    "- 一次网供水温度控制在 95 摄氏度以下。\n\n循环水泵轴承温度超过 75 摄氏度时应立即停泵检查。\n"
)
# DA's anchors of STRUCTURED: every paragraph claims line 2 (DA's markdown anchors share the first one's line)
DA_ANCHORS = [
    {"id": "d1:paragraph:0", "type": "paragraph", "preview": "第一章 适用范围", "lineStart": 2},
    {"id": "d1:heading:0", "type": "heading", "preview": "示例换热站运行规程", "lineStart": 0},
    {"id": "d1:paragraph:1", "type": "paragraph", "preview": "本规程适用于一号机组。", "lineStart": 2},
    {"id": "d1:paragraph:2", "type": "paragraph", "preview": "- 一次网供水温度控制在 95 摄氏度以下。", "lineStart": 2},
    {
        "id": "d1:paragraph:3",
        "type": "paragraph",
        "preview": "循环水泵轴承温度超过 75 摄氏度时应立即停泵检查。",
        "lineStart": 2,
    },
]
DOCLING = {
    "schema_name": "DoclingDocument",
    "pages": {"1": {"size": {"width": 595.2756, "height": 841.8898}}},
    "texts": [
        {
            "label": "section_header",
            "text": "示例换热站运行规程",
            "prov": [
                {"page_no": 1, "bbox": {"l": 72, "t": 774.2648, "r": 378, "b": 759.8648, "coord_origin": "BOTTOMLEFT"}}
            ],
        },
        {
            "label": "text",
            "text": "循环水泵轴承温度超过 75 摄氏度时应立即停泵检查。",
            "prov": [
                {"page_no": 1, "bbox": {"l": 72, "t": 620.1398, "r": 360, "b": 610.5398, "coord_origin": "BOTTOMLEFT"}}
            ],
        },
    ],
}


def _structured(monkeypatch, fake: FakeDa | None = None):
    fake = fake or FakeDa(structured=True)
    fake.extras.l1_text = STRUCTURED
    fake.extras.structure_map = [{"id": "p-md", "title": "示例换热站运行规程", "anchors": DA_ANCHORS}]
    fake.extras.pages["p-md"] = {"pageType": "structure_md", "docId": "d1", "content": STRUCTURED}
    return fake, _client(fake, monkeypatch)


def test_keyword_hits_get_their_text_and_the_anchor_at_it(monkeypatch):
    fake, client = _structured(monkeypatch)
    # DA's full-text search keeps no text, and then names the page's first anchor
    fake.extras.leveled = {
        "L1": [
            {
                "pageId": "p-md",
                "kbId": "k1",
                "docId": "d1",
                "title": "示例",
                "snippet": "",
                "score": 0.7,
                "anchorId": "d1:paragraph:0",
            }
        ]
    }
    with client as c:
        body = {"query": "循环水泵轴承温度", "options": {"mode": "keyword"}}
        (hit,) = c.post("/v1/search", json=body).json()["items"]
    assert "循环水泵轴承温度超过 75 摄氏度" in hit["content"]
    assert hit["anchor_id"] == "da_d1:paragraph:3"


def test_full_text_hits_get_the_anchor_at_their_passage(monkeypatch):
    fake, client = _structured(monkeypatch)
    # DA's default (hybrid) search hits the full-text page (L2): text, no anchor
    fake.extras.pages["p-ft"] = {"pageType": "fulltext", "docId": "d1", "content": STRUCTURED}
    fake.extras.leveled = {
        "L2": [
            {
                "pageId": "p-ft",
                "kbId": "k1",
                "docId": "d1",
                "title": "示例",
                "score": 0.03,
                "snippet": "...一号机组。\n\n- 一次网供水温度控制在 95 摄氏度以下。\n\n循环水泵轴承温度超过",
            }
        ]
    }
    with client as c:
        (hit,) = c.post("/v1/search", json={"query": "循环水泵轴承温度"}).json()["items"]
        assert hit["anchor_id"] == "da_d1:paragraph:3"
        # a passage the page does not hold names no anchor
        fake.extras.leveled["L2"][0]["snippet"] = "冷却塔风机"
        (hit,) = c.post("/v1/search", json={"query": "冷却塔"}).json()["items"]
        assert hit["anchor_id"] is None


def test_a_keyword_hit_whose_passage_has_no_anchor_names_none(monkeypatch):
    fake, client = _structured(monkeypatch)
    fake.extras.structure_map = []
    fake.extras.leveled = {
        "L1": [
            {
                "pageId": "p-md",
                "kbId": "k1",
                "docId": "d1",
                "title": "示例",
                "snippet": "",
                "score": 0.7,
                "anchorId": "d1:paragraph:0",
            }
        ]
    }
    with client as c:
        (hit,) = c.post("/v1/search", json={"query": "轴承", "options": {"mode": "keyword"}}).json()["items"]
    assert "轴承" in hit["content"] and hit["anchor_id"] is None


def test_doctags_never_reach_hit_text(client, fake):
    fake.extras.leveled = {
        "L1": [
            {
                "pageId": "p-dt",
                "kbId": "k1",
                "docId": "d1",
                "title": "示例",
                "score": 0.6,
                "snippet": "<doctag><text><loc_119><loc_302><loc_124><loc_310>板式换热器"
                "二次侧压力保持在 0.6 至 0.8 兆帕之间。</text>",
            }
        ]
    }
    (hit,) = client.post("/v1/search", json={"query": "板式换热器", "options": {"mode": "vector"}}).json()["items"]
    assert hit["content"] == "板式换热器二次侧压力保持在 0.6 至 0.8 兆帕之间。"


def test_tags_cut_by_the_snippet_are_dropped(client, fake):
    fake.extras.leveled = {
        "L1": [
            {
                "pageId": "p-dt",
                "kbId": "k1",
                "docId": "d1",
                "title": "示例",
                "score": 0.6,
                "snippet": "...119><loc_302>板式换热器二次侧压力。\n循环水泵<loc_1",
            }
        ]
    }
    (hit,) = client.post("/v1/search", json={"query": "板式换热器", "options": {"mode": "vector"}}).json()["items"]
    assert hit["content"] == "...板式换热器二次侧压力。\n循环水泵"


def test_strip_doctags_keeps_tables_readable_and_leaves_html_alone():
    from da_kb_adapter.mapping import strip_doctags

    tags = "<otsl><loc_1><loc_2><loc_3><loc_4><ched>项目<ched>上限<nl><fcel>压力<fcel>0.8<nl></otsl>"
    assert strip_doctags(tags) == "项目 | 上限\n压力 | 0.8"
    html = "<table><tr><td>压力</td></tr></table>"
    assert strip_doctags(html) == html
    assert strip_doctags("") == ""


def test_snippets_find_the_longest_piece_of_the_query():
    from da_kb_adapter.mapping import snippet_around

    text = "前言。" * 60 + "水泵轴承温度超过 75 度时停泵。" + "后记。" * 200
    snippet, at = snippet_around(text, "循环水泵轴承温度")
    assert at == text.index("水泵轴承温度") and "水泵轴承温度超过" in snippet
    assert snippet_around("无关内容", "轴承") == ("无关内容", None)


def test_evidence_gets_page_and_box_from_the_docling_json(monkeypatch):
    fake, client = _structured(monkeypatch)
    fake.extras.raw = DOCLING
    # DA's anchors made from docling's markdown have no page and no JSON path
    fake.extras.anchors["d1:paragraph:3"] = {
        "anchor": {
            "id": "d1:paragraph:3",
            "doc_id": "d1",
            "kb_id": "k1",
            "element_type": "paragraph",
            "page_number": None,
            "raw_json_path": "",
            "line_start": 2,
            "content_preview": "循环水泵轴承温度超过 75 摄氏度时应立即停泵检查。",
            "metadata": {},
        }
    }
    with client as c:
        ev = c.get("/v1/evidence/da_d1:paragraph:3").json()
        # top-left origin: y = page height - docling's bottom-left y
        assert ev["locators"] == [{"page": 1, "bbox": [72.0, 221.75, 360.0, 231.35], "line_start": 9, "line_end": 9}]
        c.get("/v1/evidence/da_d1:paragraph:3")
    # the JSON is read once per document version
    assert fake.extras.raw_reads == 1


def test_evidence_without_a_matching_item_keeps_its_lines(monkeypatch):
    fake, client = _structured(monkeypatch)
    fake.extras.raw = {**DOCLING, "texts": DOCLING["texts"][:1]}
    with client as c:
        anchors = c.get("/v1/documents/da_d1/structure").json()["anchors"]
        list_anchor = next(a for a in anchors if a["id"] == "da_d1:paragraph:2")
        ev = c.get(f"/v1/evidence/{list_anchor['id']}")
    assert ev.status_code == 200 and ev.json()["locators"] == [{"line_start": 7, "line_end": 7}]


def test_parser_items_from_mineru_and_docling():
    from da_kb_adapter.mapping import match_item, raw_items

    mineru = {
        "pdf_info": [
            {"para_blocks": []},
            {
                "para_blocks": [
                    {
                        "type": "text",
                        "bbox": [50, 60, 300, 80],
                        "lines": [{"spans": [{"content": "补水量异常"}, {"content": "增大"}]}],
                    }
                ]
            },
        ]
    }
    assert match_item(raw_items(mineru), "补水量异常增大时排查") == {"page": 2, "bbox": [50.0, 60.0, 300.0, 80.0]}
    # a table's cells and footnote count as its text; a table continued from the last page has none of its own
    cells = "<table><tr><td>泵号</td><td>扬程&amp;流量</td></tr></table>"
    table = {"type": "table", "bbox": [40, 100, 500, 300], "blocks": [
        {"type": "table_body", "lines": [{"spans": [{"type": "table", "html": cells}]}]},
        {"type": "table_footnote", "lines": [{"spans": [{"content": "注：示例数据"}]}]},
    ]}
    continued = {"type": "table", "bbox": [40, 50, 500, 90],
                 "blocks": [{"type": "table_body", "lines": [], "lines_deleted": True}]}
    tables = raw_items({"pdf_info": [{"para_blocks": [table]}, {"para_blocks": [continued]}]})
    assert tables == [{"text": "泵号扬程流量注示例数据", "page": 1, "bbox": [40.0, 100.0, 500.0, 300.0]}]
    items = raw_items(DOCLING)
    # a passage holding several items gets the box around them
    merged = match_item(items, "示例换热站运行规程\n循环水泵轴承温度超过 75 摄氏度时应立即停泵检查。")
    assert merged == {"page": 1, "bbox": [72.0, 67.62, 378.0, 231.35]}
    assert match_item(items, "完全无关") is None and raw_items(None) == []


def test_structure_windows_name_das_own_anchors(monkeypatch):
    fake, client = _structured(monkeypatch)
    with client as c:
        anchors = c.get("/v1/documents/da_d1/structure").json()["anchors"]
    assert [(a["id"], a["line_start"]) for a in anchors] == [
        ("da_d1:heading:0", 1),
        ("da_d1:paragraph:0", 3),
        ("da_d1:paragraph:1", 5),
        ("da_d1:paragraph:2", 7),
        ("da_d1:paragraph:3", 9),
    ]
    assert anchors[4]["section_title"] == "示例换热站运行规程" and anchors[4]["preview"].startswith("循环水泵轴承")


def test_chunks_carry_the_anchor_that_starts_in_them(monkeypatch):
    fake, client = _structured(monkeypatch)
    with client as c:
        chunk = c.get("/v1/documents/da_d1/chunks").json()["items"][0]
    assert chunk["anchor_id"] == "da_d1:heading:0"


def test_chunk_anchors_follow_the_text_not_das_line_numbers():
    from da_kb_adapter.mapping import anchor_for, locate_anchors

    located = locate_anchors(STRUCTURED, DA_ANCHORS)
    assert [a for _, a in located] == [
        "d1:heading:0",
        "d1:paragraph:0",
        "d1:paragraph:1",
        "d1:paragraph:2",
        "d1:paragraph:3",
    ]
    pieces = split_chunks(STRUCTURED, size=40)
    found = [anchor_for(located, start, start + len(text)) for _, start, text in pieces]
    assert found[0] == "d1:heading:0" and found[-1] == "d1:paragraph:3"
    # repeated text is placed in order
    twice = "甲\n\n重复段落\n\n乙\n\n重复段落\n"
    again = locate_anchors(
        twice,
        [
            {"id": "x:paragraph:1", "type": "paragraph", "preview": "重复段落"},
            {"id": "x:paragraph:3", "type": "paragraph", "preview": "重复段落"},
        ],
    )
    assert again == [(3, "x:paragraph:1"), (12, "x:paragraph:3")]


def test_chunks_of_plain_documents_carry_structure_anchors(client):
    chunk = client.get("/v1/documents/da_d1/chunks").json()["items"][0]
    anchors = client.get("/v1/documents/da_d1/structure").json()["anchors"]
    assert chunk["anchor_id"] == anchors[0]["id"]
    assert client.get(f"/v1/evidence/{chunk['anchor_id']}").status_code == 200


# ---- file types: what DA can parse --------------------------------------------------------------------


def test_file_types_follow_das_parsers(fake, monkeypatch):
    with _client(fake, monkeypatch) as c:
        types = c.get("/v1/capabilities").json()["file_types"]
    assert "pdf" not in types and "png" not in types and "mp3" not in types and "md" in types
    fake.extras.mineru_status = {"enabled": True, "connected": True}
    fake.extras.settings["/providers"]["defaults"].update(vlm="main-llm", audio_transcribe="emb")
    monkeypatch.setenv("DA_KB_EXTRA_FILE_TYPES", "doc, .PPT")
    with _client(fake, monkeypatch) as c:
        types = c.get("/v1/capabilities").json()["file_types"]
    assert {"pdf", "docx", "pptx", "png", "jpg", "mp3", "wav", "doc", "ppt"} <= set(types)
    assert not {"mp4", "mov", "avi", "mkv"} & set(types)
    assert len(types) == len(set(types))


def test_a_role_on_a_disabled_service_opens_nothing():
    from da_kb_adapter.offering import role_parsers

    settings = {"defaults": {"vlm": "v", "audio_transcribe": "gone"}, "providers": [{"id": "v", "enabled": False}]}
    assert role_parsers(settings) == set() and role_parsers(None) == set()


def test_platform_file_types_are_the_base_ones_plus_the_override(monkeypatch):
    monkeypatch.setenv("DA_KB_EXTRA_FILE_TYPES", "pdf")
    with _platform(monkeypatch) as c:
        types = c.get("/v1/capabilities").json()["file_types"]
    assert "pdf" in types and "png" not in types


def test_evidence_does_not_mix_block_numbering_with_das_anchors(monkeypatch):
    fake, client = _structured(monkeypatch)
    with client as c:
        # DA numbers the list item paragraph:2; the block numbering would call the next paragraph that
        assert "一次网供水温度" in c.get("/v1/evidence/da_d1:paragraph:2").json()["text"]
        # a block anchor DA does not have is not answered with another block
        assert c.get("/v1/evidence/da_d1:list:0").status_code == 404


def test_search_hits_carry_their_documents_folder(client, fake):
    fake.docs = [{**fake.docs[0], "folder_path": "规程/泵房"}, *fake.docs[1:]]
    hit = client.post("/v1/search", json={"query": "出口压力", "kb_ids": ["da_k1"], "include_wiki": False}).json()[
        "items"
    ][0]
    assert hit["doc_id"] == "da_d1" and hit["folder_path"] == "规程/泵房"


def test_wiki_status_says_when_the_platform_cut_its_page_graph(monkeypatch):
    fake = FakeDa(platform=True)
    fake.extras.graph_nodes += [{"id": "e1", "label": "循环泵", "type": "entity"}]
    fake.extras.graph_truncated = True
    with _client(fake, monkeypatch) as c:
        status = c.get("/v1/kbs/da_k1/wiki/status").json()
    assert status["partial"] is True and status["pages"]["entity"] == 1


# ---- search trace and tags, linked wiki text ------------------------------------------------------


def test_search_trace_counts_what_da_found_per_level(client):
    body = {"query": "出口压力", "kb_ids": ["da_k1"], "top_k": 5}
    plain = client.post("/v1/search", json=body).json()
    assert "trace" not in plain
    data = client.post("/v1/search", json={**body, "trace": True}).json()
    trace = data["trace"]
    # the hit outside the requested knowledge bases is not counted either
    assert trace["counts"] == {"L1": 1, "wiki": 1, "fused": 2, "selected": 2, "returned": 2}
    assert trace["reranked"] is False and trace["variants"] == [] and trace["elapsed_ms"] >= 0
    hit, report = data["items"]
    assert hit["tags"] == ["概览与结构"] and hit["level"] == "L1"
    assert "tags" not in report


def test_search_trace_of_a_level_search(client):
    body = {
        "query": "命中",
        "kb_ids": ["da_k1"],
        "top_k": 1,
        "trace": True,
        "options": {"levels": {"L0": True, "L1": False, "L2": True}},
    }
    data = client.post("/v1/search", json=body).json()
    assert data["trace"]["counts"] == {"L0": 1, "L2": 1, "fused": 2, "selected": 2, "returned": 1}
    assert [h["tags"] for h in data["items"]] == [["全文"]]
    body = {**body, "top_k": 5}
    assert [h["tags"] for h in client.post("/v1/search", json=body).json()["items"]] == [["全文"], ["摘要"]]


def test_link_titles_links_the_first_safe_mention_of_each_linked_page():
    from da_kb_adapter.mapping import link_titles

    content = "# 循环泵\n\n`冷却塔` 不链接。循环泵房内的冷却塔与[[entity/x|循环泵]]相连，冷却塔再出现。A 设备"
    refs = [
        {"slug": "entity/e2", "title": "冷却塔"},
        {"slug": "summary/d9", "title": "冷却塔"},
        {"slug": "entity/e3", "title": "循环泵房"},
        {"slug": "entity/e1", "title": "循环泵"},
        {"slug": "entity/e4", "title": "A"},
        {"slug": "entity/e5", "title": "坏[标题]"},
        {"slug": "entity/e0", "title": "设备"},
    ]
    # longest title first; never in a heading, code or an existing link; one link per title; not the page itself
    assert link_titles(content, refs, "entity/e0") == (
        "# 循环泵\n\n`冷却塔` 不链接。[[entity/e3|循环泵房]]内的[[entity/e2|冷却塔]]与[[entity/x|循环泵]]相连，"
        "冷却塔再出现。A 设备"
    )


def test_wiki_page_text_links_its_linked_pages(monkeypatch):
    fake = FakeDa(platform=True)
    x = fake.extras
    x.graph_nodes += [
        {"id": "e1", "label": "循环泵", "type": "entity"},
        {"id": "e2", "label": "冷却塔", "type": "entity"},
    ]
    x.wiki_pages["e1"] = {
        "id": "e1",
        "pageType": "entity",
        "title": "循环泵",
        "content": "# 循环泵\n\n类型: 设备\n\n出现上下文:\n- 循环泵向冷却塔供水\n- 冷却塔回水",
        "links": [{"sourcePageId": "e1", "targetPageId": "e2", "linkType": "forward"}],
    }
    with _client(fake, monkeypatch) as c:
        page = c.get("/v1/kbs/da_k1/wiki/page", params={"slug": "entity/e1"}).json()
    # the heading and the page's own name stay plain; the summary has no link syntax
    assert page["content"] == "# 循环泵\n\n类型: 设备\n\n出现上下文:\n- 循环泵向[[entity/e2|冷却塔]]供水\n- 冷却塔回水"
    assert page["summary"] == "类型: 设备"


def test_pdf_chunks_name_the_page_and_the_box_around_their_text(monkeypatch):
    fake, client = _structured(monkeypatch)
    fake.docs[0] = {**fake.docs[0], "filename": "泵房规程.pdf", "file_type": "pdf"}
    fake.extras.raw = DOCLING
    with client as c:
        c.get("/v1/kbs/da_k1/documents")
        chunk = c.get("/v1/documents/da_d1/chunks").json()["items"][0]
        c.get("/v1/documents/da_d1/chunks")
    # both items of the page lie in the one chunk: the box holds them both (top-left origin)
    assert chunk["source_locators"] == [{"page": 1, "bbox": [72.0, 67.62, 378.0, 231.35]}]
    assert fake.extras.raw_reads == 1


def test_chunks_of_documents_without_pages_read_no_parser_json(monkeypatch):
    fake, client = _structured(monkeypatch)
    fake.extras.raw = DOCLING
    with client as c:
        chunk = c.get("/v1/documents/da_d1/chunks").json()["items"][0]
    assert chunk["source_locators"] == [] and fake.extras.raw_reads == 0


def test_chunk_locators_skip_repeated_items_and_follow_long_paragraphs():
    from da_kb_adapter.mapping import chunk_locators

    items = [
        {"text": "第一节总则", "page": 1, "bbox": [10.0, 10.0, 100.0, 20.0]},
        {"text": "页眉文字", "page": 1, "bbox": [0.0, 0.0, 50.0, 5.0]},
        {"text": "第二节运行要求", "page": 2, "bbox": [10.0, 30.0, 120.0, 40.0]},
        {"text": "页眉文字", "page": 2, "bbox": [0.0, 0.0, 50.0, 5.0]},
        {"text": "很长的一段说明文字跨过了分块的边界还在继续写下去", "page": 3, "bbox": [5.0, 50.0, 200.0, 90.0]},
    ]
    texts = ["第一节 总则\n页眉文字", "第二节 运行要求\n页眉文字", "很长的一段说明文字跨过了", "分块的边界还在继续写下去"]
    first, second, head, tail = chunk_locators("pdf", texts, items)
    assert first == [{"page": 1, "bbox": [10.0, 10.0, 100.0, 20.0]}]
    assert second == [{"page": 2, "bbox": [10.0, 30.0, 120.0, 40.0]}]
    # both pieces of a paragraph cut in two take the paragraph: their first words lie in it
    paragraph = [{"page": 3, "bbox": [5.0, 50.0, 200.0, 90.0]}]
    assert head == paragraph and tail == paragraph
    assert chunk_locators("pptx", texts[:1], items) == [[{"slide": 1}]]
    assert chunk_locators("docx", texts[:1], items) == [[]] and chunk_locators("pdf", texts[:1], []) == [[]]


def test_document_counts_are_read_only_when_asked(monkeypatch):
    fake, client = _structured(monkeypatch)
    with client as c:
        plain = c.get("/v1/documents/da_d1").json()
        counted = c.get("/v1/documents/da_d1", params={"counts": "true"}).json()
    assert plain["chunk_count"] is None and plain["l1_chars"] is None
    assert counted["l1_chars"] == len(STRUCTURED) and counted["chunk_count"] == len(split_chunks(STRUCTURED))


def test_folder_response_counts_share_snapshot_and_include_root_documents(client, fake):
    response = client.get("/v1/kbs/da_k1/folders")
    assert response.status_code == 200
    value = response.json()
    assert value["stats"] == mapping.document_stats(fake.docs)
    assert value["items"] == mapping.folders(fake.docs)
