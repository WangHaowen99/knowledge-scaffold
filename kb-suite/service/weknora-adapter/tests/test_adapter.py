from __future__ import annotations

import asyncio
import json
import re
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from weknora_adapter import client as client_mod
from weknora_adapter.app import create_app
from weknora_adapter.client import WeKnora
from weknora_adapter.mapping import stitch

TEXT = "第一节 循环泵巡检。\n\n第二节 出口压力低于 0.3 MPa 联锁停机。\n\n第三节 每班记录。"


def _chunks():
    # three chunks of TEXT with a 4-character overlap, offsets in characters (synthetic)
    spans = [(0, 20), (16, 44), (40, len(TEXT))]
    return [{"id": f"c{i}", "chunk_index": i, "content": TEXT[s:e], "start_at": s, "end_at": e,
             "source_locators": [{"type": "pdf", "page": i + 1}]} for i, (s, e) in enumerate(spans)]


def ok(data, **extra) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data, **extra})


class FakeWeKnora:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.failed = 1
        self.wiki_pages: list[dict] = []
        self.kb = {"id": "kb1", "name": "测试库", "description": "", "type": "document", "knowledge_count": 2,
                   "processing_count": 1, "chunk_count": 3, "chunking_config": {"chunk_size": 500, "chunk_overlap": 50},
                   "indexing_strategy": {"vector_enabled": True, "wiki_enabled": True}}
        self.doc = {"id": "k1", "knowledge_base_id": "kb1", "type": "file", "title": "泵手册", "file_name": "pump.pdf",
                    "file_type": "PDF", "parse_status": "finalizing", "description": "泵的巡检要求"}
        self.docs = [self.doc]
        self.hits = [{"id": "c1", "knowledge_id": "k1", "knowledge_base_id": "kb1", "chunk_index": 1,
                      "knowledge_title": "泵手册", "content": "出口压力低于 0.3 MPa", "score": 0.7,
                      "matched_content": "出口压力低于 0.3 MPa", "source_locators": [{"page": 2, "type": "pdf"}]}]
        # chunk-list totals of documents other than k1
        self.chunk_totals: dict[str, int] = {}
        # full chunk lists of documents other than k1
        self.extra_chunks: dict[str, list[dict]] = {}
        self.url_answer: httpx.Response | None = None
        self.download_disposition = 'attachment; filename="pump.pdf"'
        # the tenant's retrieval settings as a fresh WeKnora keeps them: every value unset
        self.retrieval_config = {"embedding_top_k": 0, "vector_threshold": 0, "keyword_threshold": 0, "rerank_top_k": 0,
                                 "rerank_threshold": 0, "rerank_model_id": ""}
        self.models = [{"id": "m1", "type": "Embedding", "status": "active"}]
        self.search_meta = {
            "rerank": {"applied": False, "outcome": "no_model", "candidate_count": 50, "result_count": 1}
        }
        self.wiki_page = {
            "id": "w1",
            "slug": "entity/pump",
            "title": "循环泵",
            "page_type": "entity",
            "content": "正文",
            "out_links": ["concept/pressure"],
            "in_links": ["index"],
            "in_link_titles": {"index": "索引"},
            "source_refs": ["k1|泵手册"],
        }
        self.wiki_graph: httpx.Response | dict = {"nodes": [], "edges": []}
        # the answer to mode=ego when it differs from the overview's
        self.wiki_ego: httpx.Response | dict | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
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
                    "raw_path": request.url.raw_path,
                },
            )
        )
        params = request.url.params
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/knowledge-bases" and request.method == "GET":
            return ok([self.kb, {"id": "faq1", "type": "faq"}])
        if path == "/knowledge-bases" and request.method == "POST":
            return httpx.Response(201, json={"success": True, "data": {**self.kb, "id": "kb2", "name": body["name"]}})
        m = re.match(r"^/knowledge-bases/([^/]+)$", path)
        if m:
            if request.method == "PUT":
                return ok(self.kb)
            return ok({**self.kb, "id": m.group(1)})
        if re.match(r"^/knowledge-bases/[^/]+/knowledge$", path):
            status = params.get("parse_status")
            if status == "failed":
                return ok([], total=self.failed, page=1, page_size=1)
            docs = [d for d in self.docs if not status or d["parse_status"] == status]
            page, size = int(params.get("page", 1)), int(params.get("page_size", 20))
            return ok(docs[(page - 1) * size : page * size], total=len(docs), page=page, page_size=size)
        if path.endswith("/knowledge/file"):
            # WeKnora titles a file after the fileName field, without its folder
            found = re.search(rb'name="fileName"\r\n\r\n(.*?)\r\n', request.content)
            name = found.group(1).decode().rsplit("/", 1)[-1] if found else self.doc["file_name"]
            return ok(
                {
                    **self.doc,
                    "id": "k9",
                    "parse_status": "pending",
                    "title": name,
                    "file_name": name,
                    "file_type": name.rsplit(".", 1)[-1],
                }
            )
        if path.endswith("/knowledge/url"):
            return self.url_answer or ok({**self.doc, "id": "k7", "type": "url", "source": body["url"]})
        if path.endswith("/knowledge/manual"):
            return ok({**self.doc, "id": "k8", "type": "manual", "title": body["title"], "file_type": ""})
        if path == "/knowledge/k1":
            return ok(self.doc)
        if path == "/knowledge/k9" and request.method == "GET":
            return ok({**self.doc, "id": "k9"})
        if path == "/knowledge/batch-delete" and request.method == "POST":
            return ok({"deleted_count": len(body["ids"])})
        if path.endswith("/cancel-parse") and request.method == "POST":
            return ok({"parse_status": "cancelled"})
        if path == "/knowledge/missing":
            return httpx.Response(404, json={"success": False, "error": {"code": 1003, "message": "not found"}})
        m = re.match(r"^/knowledge/([^/]+)$", path)
        if m and request.method == "DELETE":
            return ok(None)
        if m and request.method == "GET" and any(d["id"] == m.group(1) for d in self.docs):
            return ok(next(d for d in self.docs if d["id"] == m.group(1)))
        if path == "/chunks/k1":
            page, size = int(request.url.params["page"]), int(request.url.params["page_size"])
            chunks = _chunks()
            return ok(chunks[(page - 1) * size : page * size], total=len(chunks), page=page, page_size=size)
        m = re.match(r"^/chunks/([^/]+)$", path)
        if m and m.group(1) in self.extra_chunks:
            chunks = self.extra_chunks[m.group(1)]
            page, size = int(params.get("page", 1)), int(params.get("page_size", 20))
            return ok(chunks[(page - 1) * size : page * size], total=len(chunks), page=page, page_size=size)
        if m and m.group(1) in self.chunk_totals:
            return ok([], total=self.chunk_totals[m.group(1)], page=1, page_size=1)
        if path == "/knowledge-search":
            return ok(self.hits, meta=self.search_meta)
        if path == "/tenants/kv/retrieval-config":
            return (
                self.retrieval_config
                if isinstance(self.retrieval_config, httpx.Response)
                else ok(self.retrieval_config)
            )
        if path == "/models":
            return ok(self.models)
        if path == "/wiki-search":
            return ok(
                [
                    {
                        "id": "w1",
                        "knowledge_base_id": "kb1",
                        "slug": "entity/pump",
                        "title": "循环泵",
                        "page_type": "entity",
                        "summary": "泵",
                    }
                ]
            )
        if path == "/knowledgebase/kb1/wiki/pages/entity/pump":
            return httpx.Response(200, json=self.wiki_page)
        if path == "/knowledgebase/kb1/wiki/graph":
            answer = self.wiki_ego if params.get("mode") == "ego" and self.wiki_ego is not None else self.wiki_graph
            return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)
        if path.startswith("/knowledgebase/kb2/wiki/"):
            return httpx.Response(400, json={"error": "Wiki feature is not enabled"})
        if path == "/knowledgebase/kb1/wiki/pages":
            pages = [w for w in self.wiki_pages if not params.get("page_type") or w["page_type"] == params["page_type"]]
            page, size = int(params.get("page", 1)), int(params.get("page_size", 20))
            return httpx.Response(200, json={"pages": pages[(page - 1) * size : page * size], "total": len(pages)})
        if path == "/knowledge/k1/download":
            return httpx.Response(
                200,
                content=b"%PDF",
                headers={"content-type": "application/pdf", "content-disposition": self.download_disposition},
            )
        return httpx.Response(404, json={"success": False, "error": {"code": 1003, "message": path}})


@pytest.fixture
def fake():
    return FakeWeKnora()


@pytest.fixture(name="client")
def adapter_client(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("WEKNORA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("WEKNORA_ADAPTER_KEY", "adapter-key")
    monkeypatch.setenv("WEKNORA_EMBEDDING_MODEL_ID", "emb")
    monkeypatch.setenv("WEKNORA_CHAT_MODEL_ID", "chat")
    client_mod.get_settings.cache_clear()
    weknora = WeKnora(httpx.AsyncClient(base_url="https://wk.example.com/api/v1", transport=httpx.MockTransport(fake)))
    with TestClient(create_app(weknora), headers={"Authorization": "Bearer adapter-key"}) as c:
        yield c
    client_mod.get_settings.cache_clear()


class FakeTenantWeKnora:
    def __init__(self):
        self.backends = {"tenant_a": FakeWeKnora(), "tenant_b": FakeWeKnora()}
        self.calls = []
        self.revoked = set()
        self.kbs = {}
        for tenant, backend in self.backends.items():
            suffix = "1" if tenant == "tenant_a" else "2"
            kb = f"kb{suffix}"
            backend.kb.update(id=kb, tenant_id=tenant)
            backend.doc.update(id=f"k{suffix}", knowledge_base_id=kb)
            backend.hits[0].update(id=f"c{suffix}", knowledge_id=f"k{suffix}", knowledge_base_id=kb)
            self.kbs[kb] = backend.kb
        second = self.backends["tenant_b"]
        second.hits[0]["score"] = 0.95
        second.extra_chunks["k2"] = _chunks()

    def __call__(self, request):
        tenant = {"demo-key-a": "tenant_a", "demo-key-b": "tenant_b"}.get(request.headers.get("X-API-Key"))
        path = request.url.path.removeprefix("/api/v1")
        body = json.loads(request.content) if request.headers.get("content-type") == "application/json" else {}
        self.calls.append((tenant, request.method, path, body))
        if tenant is None or tenant in self.revoked and path != "/health":
            return httpx.Response(401, json={"error": "unavailable"})
        backend = self.backends[tenant]
        if path == "/knowledge-bases" and request.method == "GET":
            owned = [row for row in self.kbs.values() if row["tenant_id"] == tenant]
            return ok(owned + ([self.kbs["kb1"]] if tenant == "tenant_b" and "kb1" in self.kbs else []))
        if path == "/shared-knowledge-bases":
            return ok([{"knowledge_base": self.kbs["kb1"]}] if tenant == "tenant_b" and "kb1" in self.kbs else [])
        if path == "/knowledge-bases" and request.method == "POST":
            created = {**backend.kb, "id": "kb_new", "name": body["name"]}
            self.kbs["kb_new"] = created
            return ok(created)
        match = re.match(r"^/(?:knowledge-bases|knowledgebase)/([^/]+)", path)
        if match:
            row = self.kbs.get(match[1])
            if row is None or row["tenant_id"] != tenant:
                return httpx.Response(404, json={"error": "not found"})
            if path == f"/knowledge-bases/{match[1]}":
                if request.method == "DELETE":
                    self.kbs.pop(match[1])
                    return httpx.Response(204)
                return ok(row)
            if path == f"/knowledgebase/{match[1]}/wiki/pages":
                return httpx.Response(200, json={"pages": [], "total": 0})
        match = re.fullmatch(r"/knowledge/([^/]+)", path)
        if match:
            if match[1] == backend.doc["id"]:
                return ok(backend.doc)
            if tenant == "tenant_a" and match[1] == "k2":
                return httpx.Response(403, json={"error": "forbidden"})
        return backend(request)


@pytest.fixture
def tenant_adapter(monkeypatch, tmp_path):
    fake = FakeTenantWeKnora()
    monkeypatch.setenv("WEKNORA_API_BASE", "https://wk.example.com/api/v1")
    monkeypatch.setenv("WEKNORA_API_KEY", "demo-key-a")
    monkeypatch.setenv("WEKNORA_CHANNEL_B", "demo-key-b")
    monkeypatch.setenv("WEKNORA_TENANT_KEYS", "tenant_b=WEKNORA_CHANNEL_B,tenant_a=WEKNORA_API_KEY")
    monkeypatch.delenv("WEKNORA_DEFAULT_TENANT", raising=False)
    monkeypatch.setenv("WEKNORA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("WEKNORA_ADAPTER_KEY", "adapter-key")
    monkeypatch.setenv("WEKNORA_EMBEDDING_MODEL_ID", "emb")

    def start():
        client_mod.get_settings.cache_clear()
        return TestClient(create_app(WeKnora.from_settings(httpx.MockTransport(fake))),
                          headers={"Authorization": "Bearer adapter-key"})

    yield fake, start
    client_mod.get_settings.cache_clear()


def test_tenant_routes_knowledge_base_operations(tenant_adapter):
    fake, start = tenant_adapter
    with start() as client:
        assert client.get("/v1/kbs/wk_kb2").status_code == 200
        assert client.patch("/v1/kbs/wk_kb2", json={"name": "合成库"}).status_code == 200
        assert client.get("/v1/kbs/wk_kb2/documents").json()["items"][0]["id"] == "wk_k2"
        assert client.post("/v1/kbs/wk_kb2/documents", files={"file": ("example.md", b"synthetic")}).status_code == 201
        assert client.get("/v1/kbs/wk_kb2/wiki/pages").status_code == 200
        assert client.delete("/v1/kbs/wk_kb2").status_code == 204
        assert client.get("/v1/kbs/wk_kb2").status_code == 404
    calls = [entry for entry in fake.calls if "/kb2" in entry[2]]
    assert {tenant for tenant, _, _, _ in calls} == {"tenant_b"}
    assert {method for _, method, _, _ in calls} == {"GET", "PUT", "POST", "DELETE"}


def test_shared_library_is_deduplicated_and_routed_to_owner(tenant_adapter):
    fake, start = tenant_adapter
    with start() as client:
        listed = client.get("/v1/kbs").json()["items"]
        assert sorted(kb["id"] for kb in listed) == ["wk_kb1", "wk_kb2"]
        # listing stays O(1) without per-KB detail fetches; opening the shared KB routes to its owner
        assert not any("/kb1" in path for _, _, path, _ in fake.calls)
        assert client.get("/v1/kbs/wk_kb1").status_code == 200
    assert {tenant for tenant, _, path, _ in fake.calls if "/kb1" in path} == {"tenant_a"}


def test_catalog_refreshes_for_unknown_library(tenant_adapter):
    fake, start = tenant_adapter
    with start() as client:
        assert client.get("/v1/kbs/wk_kb1").status_code == 200
        fake.kbs["kb_new"] = {**fake.kbs["kb2"], "id": "kb_new"}
        assert client.get("/v1/kbs/wk_kb_new").status_code == 200
    assert sum(path == "/knowledge-bases" for _, _, path, _ in fake.calls) == 4


def test_catalog_ttl_removes_externally_deleted_library(tenant_adapter, monkeypatch):
    fake, start = tenant_adapter
    clock = [100.0]
    monkeypatch.setattr(client_mod, "monotonic", lambda: clock[0])
    with start() as client:
        assert len(client.get("/v1/kbs").json()["items"]) == 2
        fake.kbs.pop("kb2")
        clock[0] += 31
        before = len(fake.calls)
        assert client.get("/v1/kbs/wk_kb2").status_code == 404
        assert [item["id"] for item in client.get("/v1/kbs").json()["items"]] == ["wk_kb1"]
    assert not any(path == "/knowledge-bases/kb2" for _, _, path, _ in fake.calls[before:])


def test_cross_tenant_search_merges_scores_and_caches_document_owners(tenant_adapter):
    fake, start = tenant_adapter
    with start() as client:
        result = client.post("/v1/search", json={"query": "手册", "kb_ids": ["wk_kb1", "wk_kb2"],
                                                "top_k": 1, "include_wiki": False}).json()
        assert [(item["kb_id"], item["score"]) for item in result["items"]] == [("wk_kb2", 0.95)]
        assert client.get("/v1/documents/wk_k2/chunks").status_code == 200
    calls = {tenant: body["knowledge_base_ids"] for tenant, _, path, body in fake.calls if path == "/knowledge-search"}
    assert calls == {"tenant_a": ["kb1"], "tenant_b": ["kb2"]}
    # search now reads hit documents for their details; the cached owner sends that read to tenant_b only
    assert {tenant for tenant, _, path, _ in fake.calls if path == "/knowledge/k2"} <= {"tenant_b"}


def test_cross_tenant_grep_routes_reads_by_library_and_document(tenant_adapter):
    fake, start = tenant_adapter
    with start() as client:
        response = client.post("/v1/grep", json={"pattern": "巡检", "kb_ids": ["wk_kb1", "wk_kb2"]})
        assert response.status_code == 200
        assert {match["doc_id"] for match in response.json()["matches"]} == {"wk_k1", "wk_k2"}
    assert {tenant for tenant, _, path, _ in fake.calls if path == "/chunks/k2"} == {"tenant_b"}


def test_document_cache_miss_probes_404_and_403_then_hits(tenant_adapter, monkeypatch):
    fake, start = tenant_adapter
    monkeypatch.setenv("WEKNORA_TENANT_KEYS", "tenant_a=WEKNORA_API_KEY,tenant_b=WEKNORA_CHANNEL_B")
    with start() as client:
        assert client.get("/v1/documents/wk_missing").status_code == 404
        assert client.get("/v1/documents/wk_k2").status_code == 200
        assert client.get("/v1/documents/wk_k2/chunks").status_code == 200
    assert [tenant for tenant, _, path, _ in fake.calls if path == "/knowledge/missing"] == ["tenant_a", "tenant_b"]
    assert [tenant for tenant, _, path, _ in fake.calls if path == "/knowledge/k2"] == ["tenant_a", "tenant_b"]


def test_document_list_fills_route_cache(tenant_adapter):
    fake, start = tenant_adapter
    with start() as client:
        assert client.get("/v1/kbs/wk_kb2/documents").status_code == 200
        assert client.get("/v1/documents/wk_k2/chunks").status_code == 200
    assert not any(path == "/knowledge/k2" for _, _, path, _ in fake.calls)


@pytest.mark.parametrize("default,owner", [("tenant_b", "tenant_b"), ("", "tenant_a")])
def test_create_uses_configured_or_legacy_default_tenant(tenant_adapter, monkeypatch, default, owner):
    fake, start = tenant_adapter
    monkeypatch.setenv("WEKNORA_DEFAULT_TENANT", default)
    with start() as client:
        assert client.post("/v1/kbs", json={"name": "合成库"}).json()["id"] == "wk_kb_new"
    assert [tenant for tenant, method, path, _ in fake.calls if (method, path) == ("POST", "/knowledge-bases")] == [owner]


def test_legacy_key_keeps_existing_behavior(tenant_adapter, monkeypatch):
    fake, start = tenant_adapter
    monkeypatch.delenv("WEKNORA_TENANT_KEYS")
    with start() as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        assert [item["id"] for item in client.get("/v1/kbs").json()["items"]] == ["wk_kb1"]
        assert client.get("/v1/documents/wk_k1").status_code == 200
    assert not any(path == "/shared-knowledge-bases" for _, _, path, _ in fake.calls)
    assert {tenant for tenant, _, _, _ in fake.calls} == {"tenant_a"}


def test_legacy_default_channel_can_be_separate_from_tenant_mapping(tenant_adapter, monkeypatch):
    fake, start = tenant_adapter
    monkeypatch.setenv("WEKNORA_TENANT_KEYS", "tenant_b=WEKNORA_CHANNEL_B")
    with start() as client:
        assert sorted(item["id"] for item in client.get("/v1/kbs").json()["items"]) == ["wk_kb1", "wk_kb2"]
        assert client.post("/v1/kbs", json={"name": "合成库"}).json()["id"] == "wk_kb_new"
    assert [tenant for tenant, method, path, _ in fake.calls if (method, path) == ("POST", "/knowledge-bases")] == ["tenant_a"]


def test_revoked_tenant_is_reported_without_breaking_healthy_tenant(tenant_adapter):
    fake, start = tenant_adapter
    with start() as client:
        assert client.get("/v1/kbs/wk_kb1").status_code == 200
        fake.revoked.add("tenant_a")
        listed = client.get("/v1/kbs").json()["items"]
        assert [item["id"] for item in listed] == ["wk_kb2"]
        assert client.get("/healthz").json() == {"status": "degraded", "unavailable_tenants": ["tenant_a"]}
        assert client.get("/v1/kbs/wk_kb2").status_code == 200
        assert client.get("/v1/kbs/wk_kb1").status_code == 502
        result = client.post("/v1/search", json={"query": "手册", "kb_ids": ["wk_kb1", "wk_kb2"],
                                                "include_wiki": False}).json()
        assert [item["kb_id"] for item in result["items"]] == ["wk_kb2"]
        fake.revoked.add("tenant_b")
        assert client.get("/healthz").status_code == 503


def test_key_is_required(client):
    assert client.get("/v1/capabilities", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_authz_sync_status_uses_adapter_key_and_exposes_latest(client):
    from types import SimpleNamespace

    path = "/v1/authz-sync/status"
    assert client.get(path, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get(path).json() == {"enabled": False, "latest": None}
    runner = SimpleNamespace(latest=None)
    client.app.state.authz_sync = runner
    assert client.get(path).json() == {"enabled": True, "latest": None}
    runner.latest = {"comparison": {"total": 4, "matched": 4, "differences": 0}}
    assert client.get(path).json() == {"enabled": True, "latest": runner.latest}


def test_capabilities_declare_contract_and_schema(client):
    caps = client.get("/v1/capabilities").json()
    assert caps["contract"] == "knowledge-provider/v1" and caps["role"] == "base"
    assert "wiki.read" in caps["features"] and "tools.da" not in caps["features"]
    assert set(caps["config_schema"]["properties"]) == {"chunk_size", "chunk_overlap", "wiki_enabled"}


def test_kbs_are_prefixed_and_faq_bases_hidden(client, fake):
    items = client.get("/v1/kbs").json()["items"]
    assert [kb["id"] for kb in items] == ["wk_kb1"]
    # listing stays O(1): it uses WeKnora's summary metadata without per-KB detail/document fan-out
    assert items[0]["stats"] == {
        "documents": 2,
        "completed": 1,
        "processing": 1,
        "failed": 0,
        "cancelled": 0,
        "chunks": 3,
    }
    assert items[0]["config"] == {"chunk_size": 500, "chunk_overlap": 50, "wiki_enabled": True}
    assert not any(path.startswith("/knowledge-bases/kb1") for _, path, _ in fake.calls)
    # single-KB view still reads the document list for exact status counts
    detail = client.get("/v1/kbs/wk_kb1").json()
    assert detail["stats"] == {
        "documents": 1,
        "completed": 1,
        "processing": 0,
        "failed": 0,
        "cancelled": 0,
        "chunks": 3,
        "queued": 0,
    }


def test_overview_and_nested_folders_use_one_status_snapshot_including_root_files(client, fake):
    fake.docs = [
        {**fake.doc, "id": "a", "folder_path": "alpha", "parse_status": "finalizing"},
        {**fake.doc, "id": "b", "folder_path": "alpha/child", "parse_status": "pending"},
        {**fake.doc, "id": "c", "folder_path": "beta", "parse_status": "processing"},
        {**fake.doc, "id": "d", "folder_path": "beta/child", "parse_status": "failed"},
        {**fake.doc, "id": "e", "folder_path": "", "parse_status": "completed"},
    ]
    value = client.get("/v1/kbs/wk_kb1/folders").json()
    assert value["stats"] == {"documents": 5, "completed": 2, "processing": 2,
                              "queued": 1, "failed": 1, "cancelled": 0}
    roots = [folder for folder in value["items"] if "/" not in folder["path"]]
    assert sum(folder["completed"] for folder in roots) + 1 == value["stats"]["completed"]
    assert sum(folder["processing"] for folder in roots) == value["stats"]["processing"]
    reads = [call for call in fake.calls if call[1] == "/knowledge-bases/kb1/knowledge"]
    assert len(reads) == 1 and "parse_status" not in reads[0][2]["params"]


def test_unprefixed_ids_are_not_found(client):
    assert client.get("/v1/kbs/kb1").status_code == 404
    assert client.get("/v1/documents/wk_missing").json()["error"]["code"] == "1003"


def test_create_kb_uses_configured_models(client, fake):
    kb = client.post("/v1/kbs", json={"name": "新库", "config": {"chunk_size": 800, "wiki_enabled": True}}).json()
    assert kb["id"] == "wk_kb2"
    sent = next(c for c in fake.calls if c[:2] == ("POST", "/knowledge-bases"))[2]["body"]
    assert sent["embedding_model_id"] == "emb" and sent["wiki_config"] == {"synthesis_model_id": "chat"}
    assert sent["chunking_config"]["chunk_size"] == 800 and sent["indexing_strategy"]["wiki_enabled"] is True


def test_documents_map_status_and_summary(client):
    docs = client.get("/v1/kbs/wk_kb1/documents").json()
    doc = docs["items"][0]
    assert doc["id"] == "wk_k1" and doc["kb_id"] == "wk_kb1" and doc["file_type"] == "pdf"
    # finalizing is already searchable
    assert doc["parse_status"] == "completed" and doc["summary"] == "泵的巡检要求"


def _retain_synthetic_image(tmp_path, doc_id="k1"):
    # Synthetic bytes exercise original preservation without an image decoder.
    folder = tmp_path / "state" / "image-originals" / doc_id
    folder.mkdir(parents=True)
    data = b"synthetic-image-original"
    (folder / "original").write_bytes(data)
    (folder / "metadata.json").write_text(json.dumps({
        "name": "synthetic.png", "size": len(data), "content_type": "image/png", "kb_id": "kb1",
    }), encoding="utf-8")
    return folder, data


def test_legacy_image_original_remains_downloadable_without_conversion(client, fake, tmp_path):
    _, data = _retain_synthetic_image(tmp_path)
    fake.doc.update(file_name="synthetic.png.image-ocr.pdf", title="synthetic.png.image-ocr.pdf", file_type="pdf")
    view = client.get("/v1/documents/wk_k1").json()
    assert (view["file_name"], view["file_type"], view["file_size"]) == ("synthetic.png", "png", len(data))
    response = client.get("/v1/documents/wk_k1/file")
    assert response.content == data and response.headers["content-type"] == "image/png"
    assert "synthetic.png" in response.headers["content-disposition"]
    assert not any(path.endswith("/download") for _, path, _ in fake.calls)


def test_legacy_original_still_requires_an_existing_upstream_document(client, tmp_path):
    _retain_synthetic_image(tmp_path, "missing")
    assert client.get("/v1/documents/wk_missing/file").status_code == 404


def test_deleting_a_legacy_image_cleans_its_original(client, tmp_path):
    folder, _ = _retain_synthetic_image(tmp_path)
    assert client.delete("/v1/documents/wk_k1").status_code == 204
    assert not folder.exists()


def test_deleting_a_knowledge_base_cleans_its_legacy_originals(client, tmp_path):
    folder, _ = _retain_synthetic_image(tmp_path)
    assert client.delete("/v1/kbs/wk_kb1").status_code == 204
    assert not folder.exists()


def test_text_documents_are_published(client, fake):
    client.post("/v1/kbs/wk_kb1/documents/text", json={"title": "", "text": "标题行\n正文"})
    sent = fake.calls[-1][2]["body"]
    assert sent["status"] == "publish" and sent["title"] == "标题行"


def test_upload_keeps_folder_in_file_name(client, fake):
    doc = client.post(
        "/v1/kbs/wk_kb1/documents", files={"file": ("a.md", b"# x")}, data={"folder_path": "手册/泵"}
    ).json()
    assert doc["id"] == "wk_k9"
    raw = fake.calls[-1][2]["raw"]
    assert "手册/泵/a.md".encode() in raw and b'name="channel"' in raw


def test_chunks_window_spans_pages(client, monkeypatch):
    from weknora_adapter import app as app_mod

    monkeypatch.setattr(app_mod, "CHUNK_PAGE", 2)
    page = client.get("/v1/documents/wk_k1/chunks?offset=1&limit=2").json()
    assert [c["seq"] for c in page["items"]] == [1, 2] and page["total"] == 3
    assert page["items"][0]["id"] == "wk_c1" and page["items"][0]["source_locators"] == [{"page": 2}]


def test_l1_is_stitched_without_overlap(client):
    assert client.get("/v1/documents/wk_k1/content?level=L1").text == TEXT
    assert client.get("/v1/documents/wk_k1/content?level=L0").text == "泵的巡检要求"


def test_document_counts_are_read_only_when_asked(client, fake):
    fake.doc = {**fake.doc, "parse_status": "completed"}
    plain = client.get("/v1/documents/wk_k1").json()
    counted = client.get("/v1/documents/wk_k1", params={"counts": "true"}).json()
    assert plain["l1_chars"] is None
    # the word count is that of the text the content route gives
    assert counted["l1_chars"] == len(TEXT) and counted["chunk_count"] == 3


def test_document_counts_wait_for_parsing(client, fake):
    fake.doc = {**fake.doc, "parse_status": "processing"}
    counted = client.get("/v1/documents/wk_k1", params={"counts": "true"}).json()
    assert counted["l1_chars"] is None and counted["chunk_count"] is None


def test_stitch_falls_back_to_blank_lines():
    chunks = [{"chunk_index": 0, "content": "甲"}, {"chunk_index": 1, "content": "乙", "start_at": 5, "end_at": 9}]
    assert stitch(chunks) == "甲\n\n乙"


def test_search_maps_hits_and_adds_wiki(client, fake):
    data = client.post("/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "top_k": 5}).json()
    hit, wiki = data["items"]
    assert hit["doc_id"] == "wk_k1" and hit["kb_id"] == "wk_kb1" and hit["locators"] == [{"page": 2}]
    assert wiki["chunk_type"] == "wiki_page" and wiki["wiki_slug"] == "entity/pump"
    sent = next(c for c in fake.calls if c[1] == "/knowledge-search")[2]["body"]
    assert sent["knowledge_base_ids"] == ["kb1"]


def test_wiki_page_and_disabled_wiki(client):
    page = client.get("/v1/kbs/wk_kb1/wiki/page", params={"slug": "entity/pump"}).json()
    assert page["sources"] == [{"id": "wk_k1", "title": "泵手册", "file_name": "pump.pdf", "folder_path": ""}]
    assert page["linked_from"][0]["title"] == "索引"
    assert client.get("/v1/kbs/wk_kb2/wiki/status").json()["enabled"] is False


def test_file_download_streams(client):
    r = client.get("/v1/documents/wk_k1/file")
    assert r.content == b"%PDF" and "pump.pdf" in r.headers["content-disposition"]


def test_structure_reads_the_stitched_text(client):
    win = client.get("/v1/documents/wk_k1/structure", params={"limit": 15}).json()
    assert win["total_chars"] == len(TEXT) and win["has_more"] and win["anchors"][0]["id"].startswith("wk_k1:")
    assert client.get("/v1/documents/wk_k1/structure", params={"heading": "没有"}).status_code == 404


def test_grep_over_documents(client):
    data = client.post("/v1/grep", json={"pattern": "出口压力", "kb_ids": ["wk_kb1"]}).json()
    assert data["total_documents"] == 1 and data["matches"][0]["doc_id"] == "wk_k1"
    assert data["matches"][0]["lines"][0]["line_number"] == 3
    assert client.post("/v1/grep", json={"pattern": ""}).status_code == 400


def test_chunked_upload_ingests_through_weknora(client, fake, tmp_path, monkeypatch):
    monkeypatch.setenv("WEKNORA_UPLOAD_DIR", str(tmp_path))
    client_mod.get_settings.cache_clear()
    begin = client.post("/v1/uploads", json={"kb_id": "wk_kb1", "file_name": "a.md", "file_size": 3}).json()
    assert begin["upload_id"].startswith("wk_")
    client.put(f"/v1/uploads/{begin['upload_id']}/parts/0", content=b"# x")
    doc = client.post(f"/v1/uploads/{begin['upload_id']}/complete")
    assert doc.status_code == 201 and doc.json()["id"] == "wk_k9"
    assert fake.calls[-1][1] == "/knowledge-bases/kb1/knowledge/file" and b"# x" in fake.calls[-1][2]["raw"]
    bad = client.post(
        "/v1/uploads", json={"kb_id": "wk_kb1", "file_name": "a.md", "file_size": 3, "sha256": "0" * 64}
    ).json()
    client.put(f"/v1/uploads/{bad['upload_id']}/parts/0", content=b"# x")
    assert client.post(f"/v1/uploads/{bad['upload_id']}/complete").json()["error"]["code"] == "checksum_mismatch"


# ---- ids and names never steer the upstream URL ------------------------------


def test_wiki_slug_cannot_leave_the_knowledge_base(client, fake):
    r = client.get("/v1/kbs/wk_kb1/wiki/page", params={"slug": "../../../kbB/wiki/pages/secret"})
    assert r.status_code == 404 and not any("kbB" in c[1] for c in fake.calls)
    client.get("/v1/kbs/wk_kb1/wiki/page", params={"slug": "entity/a?b#c"})
    assert fake.calls[-1][2]["raw_path"] == b"/api/v1/knowledgebase/kb1/wiki/pages/entity/a%3Fb%23c"


def test_ids_that_were_never_issued_do_not_reach_weknora(client, fake):
    for path in ("/v1/kbs/wk_..", "/v1/documents/wk_a%3Fb", "/v1/documents/wk_%2E%2E/chunks", "/v1/kbs/wk_a%2Cb"):
        assert client.get(path).status_code == 404, path
    assert fake.calls == []


# ---- paging and filters ----------------------------------------------------------


def _docs(n: int, status: str = "completed") -> list[dict]:
    return [
        {"id": f"k{i}", "knowledge_base_id": "kb1", "parse_status": status, "created_at": f"2026-01-01T00:{99 - i:02d}"}
        for i in range(n)
    ]


def test_document_window_with_an_unaligned_offset(client, fake):
    fake.docs = _docs(100)
    page = client.get("/v1/kbs/wk_kb1/documents", params={"offset": 30, "limit": 20}).json()
    assert [d["id"] for d in page["items"]] == [f"wk_k{i}" for i in range(30, 50)] and page["total"] == 100


def test_status_filter_covers_every_weknora_status_behind_it(client, fake):
    fake.docs = [{**d, "parse_status": "finalizing" if i % 2 else "completed"} for i, d in enumerate(_docs(6))]
    page = client.get("/v1/kbs/wk_kb1/documents", params={"status": "completed", "offset": 1, "limit": 4}).json()
    assert [d["id"] for d in page["items"]] == ["wk_k1", "wk_k2", "wk_k3", "wk_k4"] and page["total"] == 6
    sent = {c[2]["params"].get("parse_status") for c in fake.calls if c[1] == "/knowledge-bases/kb1/knowledge"}
    assert sent == {"completed", "finalizing"}
    assert client.get("/v1/kbs/wk_kb1/documents", params={"status": "nonsense"}).json() == {"items": [], "total": 0}


def test_no_non_contract_status_and_cancelled_is_not_completed(client, fake):
    fake.docs = [{**fake.doc, "parse_status": "deleting"}, {**fake.doc, "id": "k2", "parse_status": "cancelled"}]
    fake.kb = {**fake.kb, "knowledge_count": 5}
    assert [d["parse_status"] for d in client.get("/v1/kbs/wk_kb1/documents").json()["items"]] == [
        "processing",
        "cancelled",
    ]
    stats = client.get("/v1/kbs/wk_kb1").json()["stats"]
    assert stats["cancelled"] == 1 and stats["documents"] == 2 and stats["completed"] == 0


def test_document_total_follows_the_list_not_the_lagging_count(client, fake):
    # WeKnora deletes in the background and its knowledge_count stays stale for minutes
    fake.docs = [
        {**fake.doc, "parse_status": "completed"},
        {**fake.doc, "id": "k2", "parse_status": "completed"},
        {**fake.doc, "id": "k3", "parse_status": "completed"},
    ]
    fake.kb = {**fake.kb, "knowledge_count": 7, "processing_count": 0}
    fake.failed = 0
    stats = client.get("/v1/kbs/wk_kb1").json()["stats"]
    assert stats["documents"] == 3 and stats["completed"] == 3


def test_processing_total_matches_the_filter_despite_stale_upstream_counter(client, fake):
    fake.kb = {**fake.kb, "processing_count": 9}
    fake.docs = [{**fake.doc, "parse_status": "completed"},
                 {**fake.doc, "id": "k2", "parse_status": "processing"}]
    fake.failed = 0
    stats = client.get("/v1/kbs/wk_kb1").json()["stats"]
    filtered = client.get("/v1/kbs/wk_kb1/documents", params={"status": "processing"}).json()
    assert stats["processing"] == filtered["total"] == 1
    assert stats["completed"] == 1


def test_wiki_pages_concept_filter_and_window(client, fake):
    fake.wiki_pages = [
        {"id": f"w{i}", "slug": f"p{i}", "title": f"页{i}", "page_type": t}
        for i, t in enumerate(["concept", "synthesis", "entity", "comparison", "concept"])
    ]
    concept = client.get("/v1/kbs/wk_kb1/wiki/pages", params={"type": "concept"}).json()
    assert sorted(p["slug"] for p in concept["items"]) == ["p0", "p1", "p3", "p4"] and concept["total"] == 4
    assert {p["page_type"] for p in concept["items"]} == {"concept"}
    assert all(p["id"].startswith("wk_") for p in concept["items"])
    page = client.get("/v1/kbs/wk_kb1/wiki/pages", params={"offset": 3, "limit": 2}).json()
    assert [p["slug"] for p in page["items"]] == ["p3", "p4"]


def test_wiki_pages_and_graph_are_empty_when_wiki_is_off(client):
    assert client.get("/v1/kbs/wk_kb2/wiki/pages").json() == {"items": [], "total": 0}
    assert client.get("/v1/kbs/wk_kb2/wiki/graph").json() == {"nodes": [], "edges": []}
    assert client.get("/v1/kbs/wk_kb2/wiki/graph", params={"center": "entity/pump"}).json() == {
        "nodes": [],
        "edges": [],
    }


def _graph_node(slug: str, link_count: int, page_type: str = "entity") -> dict:
    return {"slug": slug, "title": slug.rsplit("/", 1)[-1], "page_type": page_type, "link_count": link_count}


# WeKnora's overview order: link count, then its own tie-breaks (here entity/z was updated last)
OVERVIEW_GRAPH = {
    "nodes": [
        _graph_node("concept/d", 3, "synthesis"),
        _graph_node("entity/z", 2),
        _graph_node("entity/a", 2),
        _graph_node("entity/c", 1),
    ],
    "edges": [
        {"source": "concept/d", "target": "entity/z"},
        {"source": "concept/d", "target": "entity/a"},
        {"source": "concept/d", "target": "entity/c"},
        {"source": "entity/z", "target": "entity/a"},
    ],
}


def test_wiki_graph_overview_ranks_by_link_count_then_slug(client, fake):
    fake.wiki_graph = OVERVIEW_GRAPH
    graph = client.get("/v1/kbs/wk_kb1/wiki/graph", params={"limit": 2}).json()
    assert [(n["slug"], n["page_type"], n["degree"]) for n in graph["nodes"]] == [
        ("concept/d", "concept", 3),
        ("entity/a", "entity", 2),
    ]
    assert graph["edges"] == [{"source": "concept/d", "target": "entity/a"}]
    # the pool is read whatever the limit, so the ties are ranked over all of it
    sent = [c[2]["params"] for c in fake.calls if c[1] == "/knowledgebase/kb1/wiki/graph"]
    assert sent == [{"mode": "overview", "limit": "2000"}]


def test_wiki_graph_centre_then_neighbours_then_the_most_linked(client, fake):
    fake.wiki_graph = OVERVIEW_GRAPH
    # a page outside the overview pool, linked with entity/c only; the index page is no subject
    fake.wiki_ego = {
        "nodes": [_graph_node("entity/lone", 1), _graph_node("entity/c", 1), _graph_node("index", 1, "index")],
        "edges": [{"source": "entity/lone", "target": "entity/c"}, {"source": "index", "target": "entity/lone"}],
    }
    graph = client.get("/v1/kbs/wk_kb1/wiki/graph", params={"center": "entity/lone", "limit": 3}).json()
    assert [n["slug"] for n in graph["nodes"]] == ["entity/lone", "entity/c", "concept/d"]
    assert {(e["source"], e["target"]) for e in graph["edges"]} == {
        ("entity/lone", "entity/c"),
        ("concept/d", "entity/c"),
    }
    ego = next(c[2]["params"] for c in fake.calls if c[2]["params"].get("mode") == "ego")
    assert ego["center"] == "entity/lone" and ego["depth"] == "1" and "index" in ego["types"].split(",")
    # an index page is shown only as the centre
    fake.wiki_ego = {"nodes": [_graph_node("index", 0, "index")], "edges": []}
    centred = client.get("/v1/kbs/wk_kb1/wiki/graph", params={"center": "index", "limit": 2}).json()
    assert [(n["slug"], n["page_type"]) for n in centred["nodes"]] == [("index", "index"), ("concept/d", "concept")]
    # a centre WeKnora does not have gives the overview
    fake.wiki_ego = httpx.Response(500, json={"error": 'ego center slug "gone" not found'})
    unknown = client.get("/v1/kbs/wk_kb1/wiki/graph", params={"center": "gone"}).json()
    assert [n["slug"] for n in unknown["nodes"]] == ["concept/d", "entity/a", "entity/z", "entity/c"]


# ---- search ------------------------------------------------------------------------


def test_min_score_does_not_filter_on_the_weknora_score(client):
    data = client.post(
        "/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "min_score": 0.99, "include_wiki": False}
    ).json()
    assert len(data["items"]) == 1 and data["items"][0]["relevance"] is None


def test_matched_content_is_not_reported_as_a_question(client):
    hit = client.post("/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "include_wiki": False}).json()[
        "items"
    ][0]
    assert "matched_question" not in hit


def test_search_is_capped_and_ordered_with_wiki_hits(client, fake):
    fake.hits = [{**fake.hits[0], "id": f"c{i}", "score": s} for i, s in enumerate([0.2, 0.9, 0.5])]
    plain = client.post(
        "/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "top_k": 2, "include_wiki": False}
    ).json()
    assert [h["chunk_id"] for h in plain["items"]] == ["wk_c1", "wk_c2"]
    mixed = client.post("/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "top_k": 2}).json()["items"]
    scores = [h["score"] for h in mixed]
    assert len(mixed) == 2 and scores == sorted(scores, reverse=True)
    assert mixed[0]["chunk_id"] == "wk_c1" and mixed[0]["weknora_score"] == 0.9


def test_l2_is_unsupported(client):
    r = client.get("/v1/documents/wk_k1/content", params={"level": "L2"})
    assert r.status_code == 501 and r.json()["error"]["code"] == "unsupported"


# ---- knowledge-base config ---------------------------------------------------------


def test_cleared_numbers_mean_not_set(client, fake):
    assert (
        client.post("/v1/kbs", json={"name": "新库", "config": {"chunk_size": None, "chunk_overlap": None}}).status_code
        == 201
    )
    sent = next(c for c in fake.calls if c[:2] == ("POST", "/knowledge-bases"))[2]["body"]["chunking_config"]
    assert (sent["chunk_size"], sent["chunk_overlap"]) == (1000, 200)
    assert (
        client.patch("/v1/kbs/wk_kb1", json={"config": {"chunk_overlap": None, "wiki_enabled": None}}).status_code
        == 200
    )
    put = next(c for c in fake.calls if c[:2] == ("PUT", "/knowledge-bases/kb1"))[2]["body"]["config"]
    assert put["chunking_config"]["chunk_overlap"] == 50 and put["indexing_strategy"]["wiki_enabled"] is True


def test_bad_numbers_are_a_400(client):
    for config in ({"chunk_size": "abc"}, {"chunk_size": 50}, {"chunk_overlap": 2.5}, {"chunk_size": True}):
        r = client.post("/v1/kbs", json={"name": "新库", "config": config})
        assert (
            r.status_code == 400
            and r.json()["error"]["code"] == "bad_request"
            and "整数" in r.json()["error"]["message"]
        )
    r = client.patch("/v1/kbs/wk_kb1", json={"config": {"chunk_overlap": 600}})
    assert r.status_code == 400 and "分块重叠" in r.json()["error"]["message"]


def test_a_single_page_of_a_disabled_wiki_is_not_found(client):
    r = client.get("/v1/kbs/wk_kb2/wiki/page", params={"slug": "entity/pump"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


# ---- knowledge-base chunk statistics ---------------------------------------------------


def _chunk_calls(fake: FakeWeKnora) -> list[str]:
    return sorted(c[1] for c in fake.calls if c[1].startswith("/chunks/"))


def test_chunk_stats_add_up_the_documents_when_weknora_counts_none(fake, monkeypatch, tmp_path):
    # WeKnora fills chunk_count for FAQ knowledge bases only
    monkeypatch.setenv("WEKNORA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("WEKNORA_ADAPTER_KEY", "adapter-key")
    monkeypatch.setenv("WEKNORA_EMBEDDING_MODEL_ID", "emb")
    monkeypatch.setenv("WEKNORA_CHAT_MODEL_ID", "chat")
    monkeypatch.setenv("WEKNORA_CHUNK_COOLDOWN_S", "0")
    monkeypatch.setenv("WEKNORA_KB_DOCS_TTL_S", "0")
    monkeypatch.setenv("WEKNORA_KB_LIST_TTL_S", "0")
    client_mod.get_settings.cache_clear()
    fake.kb = {**fake.kb, "chunk_count": 0, "knowledge_count": 3, "processing_count": 1}
    fake.docs = [
        {**fake.doc, "updated_at": "2026-01-01T00:00:00Z"},
        {**fake.doc, "id": "k2", "parse_status": "completed", "updated_at": "2026-01-01T00:00:00Z"},
        {**fake.doc, "id": "k3", "parse_status": "pending"},
    ]
    fake.chunk_totals = {"k2": 2, "k3": 99}
    weknora = WeKnora(httpx.AsyncClient(base_url="https://wk.example.com/api/v1", transport=httpx.MockTransport(fake)))
    with TestClient(create_app(weknora), headers={"Authorization": "Bearer adapter-key"}) as c:
        # listing does not trigger chunk counting before a single-KB view has populated the cache
        assert "chunks" not in c.get("/v1/kbs").json()["items"][0]["stats"]
        assert _chunk_calls(fake) == []
        # single-KB view computes chunk totals once, reusing the fetched docs
        assert c.get("/v1/kbs/wk_kb1").json()["stats"]["chunks"] == 3 + 2
        assert sum(path == "/knowledge-bases/kb1/knowledge" for _, path, _ in fake.calls) == 1
        # listing echoes the cached chunk total without making extra upstream requests
        assert c.get("/v1/kbs").json()["items"][0]["stats"]["chunks"] == 3 + 2
        # computed once within its TTL; a pending document has no chunks to ask about
        assert _chunk_calls(fake) == ["/chunks/k1", "/chunks/k2"]
        # a new document refreshes the total on the single-KB view, asking only about that document
        fake.docs.append({**fake.doc, "id": "k4", "parse_status": "completed", "updated_at": "2026-01-02T00:00:00Z"})
        fake.chunk_totals["k4"] = 4
        fake.kb = {**fake.kb, "knowledge_count": 4}
        assert c.get("/v1/kbs/wk_kb1").json()["stats"]["chunks"] == 3 + 2 + 4
        assert c.get("/v1/kbs").json()["items"][0]["stats"]["chunks"] == 3 + 2 + 4
        assert _chunk_calls(fake) == ["/chunks/k1", "/chunks/k2", "/chunks/k4"]
    client_mod.get_settings.cache_clear()


def test_chunk_stats_read_every_page_of_documents(client, fake, monkeypatch):
    from weknora_adapter import app as app_mod

    monkeypatch.setattr(app_mod, "DOC_PAGE", 2)
    fake.kb = {**fake.kb, "chunk_count": 0, "knowledge_count": 6}
    fake.docs = _docs(6)
    # k1 has the three chunks of _chunks(); k5 is gone by the time it is counted
    fake.chunk_totals = {"k0": 1, "k2": 3, "k3": 4, "k4": 5}
    assert client.get("/v1/kbs/wk_kb1").json()["stats"]["chunks"] == 1 + 3 + 3 + 4 + 5


def test_listing_does_not_wait_for_a_slow_chunk_count(fake, monkeypatch):
    from weknora_adapter import app as app_mod

    monkeypatch.setenv("WEKNORA_ADAPTER_KEY", "adapter-key")
    monkeypatch.setenv("WEKNORA_KB_LIST_TTL_S", "0")
    client_mod.get_settings.cache_clear()
    monkeypatch.setattr(app_mod, "CHUNK_WAIT_S", 0.05)
    fake.kb = {**fake.kb, "chunk_count": 0, "knowledge_count": 16}
    fake.docs = _docs(16)
    fake.chunk_totals = {f"k{i}": 1 for i in range(16) if i != 1}

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/v1/chunks/"):
            await asyncio.sleep(0.3)
        return fake(request)

    weknora = WeKnora(httpx.AsyncClient(base_url="https://wk.example.com/api/v1", transport=httpx.MockTransport(slow)))
    with TestClient(create_app(weknora), headers={"Authorization": "Bearer adapter-key"}) as c:
        # listing answers immediately without triggering chunk scans
        listed_first = c.get("/v1/kbs").json()["items"][0]["stats"]
        assert "chunks" not in listed_first and listed_first["documents"] == 16
        assert not any(path.startswith("/chunks/") for _, path, _ in fake.calls)
        # single-KB view starts the background count and answers after CHUNK_WAIT_S without blocking
        first = c.get("/v1/kbs/wk_kb1").json()["stats"]
        assert "chunks" not in first and first["documents"] == 16
        deadline = time.monotonic() + 10
        stats = listed_first
        while "chunks" not in stats and time.monotonic() < deadline:
            time.sleep(0.05)
            stats = c.get("/v1/kbs").json()["items"][0]["stats"]
        assert stats["chunks"] == 15 + 3
    client_mod.get_settings.cache_clear()


# ---- uploads: encodings, JSON, long names ---------------------------------------------


def _file_part(raw: bytes) -> tuple[str, bytes]:
    """(file name, content) of the multipart ``file`` field sent to WeKnora."""

    found = re.search(rb'name="file"; filename="([^"]*)"\r\n(?:[^\r\n]+\r\n)*\r\n(.*?)\r\n--', raw, re.S)
    return found.group(1).decode(), found.group(2)


def _form_field(raw: bytes, name: str) -> str:
    return re.search(rb'name="' + name.encode() + rb'"\r\n\r\n(.*?)\r\n', raw).group(1).decode()


def test_text_files_reach_weknora_as_utf8(client, fake):
    text = "编码测试，标记 SAMPLE-MARK-0017。\n生僻字：𠀀𪚥\n"
    table = "日期,指标\n2026-01-01,样例\n"
    for name, data, expected in (
        ("a.txt", text.encode("utf-16-le"), text),  # no byte order mark
        ("b.txt", text.encode("utf-16"), text),
        ("c.md", text.encode("gb18030"), text),
        ("d.csv", table.encode("gbk"), table),
    ):
        assert client.post("/v1/kbs/wk_kb1/documents", files={"file": (name, data)}).status_code == 201, name
        assert _file_part(fake.calls[-1][2]["raw"])[1] == expected.encode("utf-8"), name
    # UTF-8, byte order mark included, goes through byte for byte
    bom = ("\ufeff" + table).encode("utf-8")
    client.post("/v1/kbs/wk_kb1/documents", files={"file": ("e.csv", bom)})
    assert _file_part(fake.calls[-1][2]["raw"])[1] == bom


def test_text_of_unknown_encoding_is_refused_not_garbled(client, fake):
    r = client.post("/v1/kbs/wk_kb1/documents", files={"file": ("x.txt", bytes(range(256)) * 4)})
    assert (
        r.status_code == 400 and r.json()["error"]["code"] == "bad_encoding" and "UTF-8" in r.json()["error"]["message"]
    )
    assert not any(c[1].endswith("/knowledge/file") for c in fake.calls)
    # other types are WeKnora's to read
    assert client.post("/v1/kbs/wk_kb1/documents", files={"file": ("x.pdf", bytes(range(256)))}).status_code == 201


def test_json_reaches_weknora_as_text_and_shows_as_json(client, fake):
    valid = '[{"编号": "SAMPLE-JSON-0001"}, {"编号": "SAMPLE-JSON-0002"}]'.encode()
    broken = b'{"note": "broken", "mark": "SAMPLE-JSON-0003", '
    for name, data in (("list.json", valid), ("broken.json", broken)):
        doc = client.post("/v1/kbs/wk_kb1/documents", files={"file": (name, data)}, data={"folder_path": "数据"}).json()
        sent = fake.calls[-1][2]["raw"]
        # the original bytes, under a name WeKnora reads as plain text
        assert _file_part(sent) == (name + ".as-text.txt", data)
        assert _form_field(sent, "fileName") == f"数据/{name}.as-text.txt"
        assert (doc["title"], doc["file_name"], doc["file_type"]) == (name, name, "json")
    client.post("/v1/kbs/wk_kb1/documents", files={"file": ("notes.txt", b"plain")})
    assert _file_part(fake.calls[-1][2]["raw"])[0] == "notes.txt"

    fake.hits = [
        {**fake.hits[0], "knowledge_title": "list.JSON.as-text.txt", "knowledge_filename": "list.JSON.as-text.txt"}
    ]
    hit = client.post("/v1/search", json={"query": "SAMPLE", "kb_ids": ["wk_kb1"], "include_wiki": False}).json()[
        "items"
    ][0]
    assert (hit["title"], hit["file_name"]) == ("list.JSON", "list.JSON")
    fake.download_disposition = "attachment; filename*=UTF-8''%E6%95%B0%E6%8D%AE.json.as-text.txt"
    assert (
        client.get("/v1/documents/wk_k1/file").headers["content-disposition"]
        == "attachment; filename*=UTF-8''%E6%95%B0%E6%8D%AE.json"
    )


def test_users_own_json_txt_files_keep_their_name(client, fake):
    doc = client.post("/v1/kbs/wk_kb1/documents", files={"file": ("导出.json.txt", b'{"a": 1}')}).json()
    assert _file_part(fake.calls[-1][2]["raw"])[0] == "导出.json.txt"
    assert (doc["title"], doc["file_name"], doc["file_type"]) == ("导出.json.txt", "导出.json.txt", "txt")
    fake.hits = [{**fake.hits[0], "knowledge_title": "导出.json.txt", "knowledge_filename": "导出.json.txt"}]
    hit = client.post("/v1/search", json={"query": "a", "kb_ids": ["wk_kb1"], "include_wiki": False}).json()["items"][0]
    assert hit["title"] == "导出.json.txt"
    fake.download_disposition = 'attachment; filename="export.json.txt"'
    assert (
        client.get("/v1/documents/wk_k1/file").headers["content-disposition"]
        == 'attachment; filename="export.json.txt"'
    )


def test_json_can_stay_with_weknoras_json_reader(client, fake, monkeypatch):
    monkeypatch.setenv("WEKNORA_JSON_AS_TEXT", "false")
    client_mod.get_settings.cache_clear()
    client.post("/v1/kbs/wk_kb1/documents", files={"file": ("a.json", b"{}")})
    assert _file_part(fake.calls[-1][2]["raw"])[0] == "a.json"


def test_long_file_names_fit_weknoras_column(client, fake):
    client.post("/v1/kbs/wk_kb1/documents", files={"file": ("名" * 300 + ".md", b"# x")})
    sent = _form_field(fake.calls[-1][2]["raw"], "fileName")
    assert len(sent) == 255 and sent.endswith("….md") and sent.startswith("名" * 200)
    client.post("/v1/kbs/wk_kb1/documents", files={"file": ("名" * 300 + ".json", b"{}")})
    assert len(_form_field(fake.calls[-1][2]["raw"], "fileName")) == 255


def test_only_the_base_name_is_fitted_under_a_folder(client, fake):
    # WeKnora splits fileName at its last '/': the folder goes to folder_path (varchar(1024),
    # fitted by WeKnora itself), the base name to file_name and title (varchar(255))
    folder = "/".join(["很长的文件夹名" * 10] * 3)
    doc = client.post(
        "/v1/kbs/wk_kb1/documents", files={"file": ("名" * 300 + ".md", b"# x")}, data={"folder_path": folder}
    ).json()
    sent_folder, _, sent_name = _form_field(fake.calls[-1][2]["raw"], "fileName").rpartition("/")
    assert sent_folder == folder and len(sent_name) == 255 and sent_name.endswith("….md")
    assert len(doc["title"]) == 255 and doc["title"] == sent_name


def test_long_titles_are_cut_to_weknoras_column(client, fake):
    r = client.post("/v1/kbs/wk_kb1/documents/text", json={"title": "标" * 301, "text": "正文"})
    sent = fake.calls[-1][2]["body"]["title"]
    # stored again as "<title>.md" in file_name, also varchar(255)
    assert r.status_code == 201 and sent == "标" * 251 + "…" and len(sent + ".md") == 255
    assert r.json()["title"] == sent
    client.post("/v1/kbs/wk_kb1/documents/text", json={"title": "题" * 252, "text": "正文"})
    assert fake.calls[-1][2]["body"]["title"] == "题" * 252


# ---- URL import: refused addresses ---------------------------------------------------------

# the shape of WeKnora's SSRF answer (FormatSSRFError), synthetic addresses
SSRF_RESOLVED = (
    "URL 未通过安全校验：SSRF validation failed: hostname intranet.example.com resolves to restricted IP "
    "192.0.2.15: private IP。如该地址确实可信，请联系运维在服务端环境变量 SSRF_WHITELIST_EXTRA 中加入该主机，"
    "示例：SSRF_WHITELIST_EXTRA=intranet.example.com,*.example.com,192.0.2.0/24"
)
SSRF_DIRECT_IP = (
    "URL 未通过安全校验：SSRF validation failed: direct IP address access is not allowed, use domain name "
    "or add to SSRF_WHITELIST。如该地址确实可信，请联系运维在服务端环境变量 SSRF_WHITELIST_EXTRA 中加入该主机"
)


def _weknora_error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"success": False, "error": {"code": 1000, "message": message}})


def test_refused_internal_urls_do_not_reveal_the_network(client, fake):
    for message in (SSRF_RESOLVED, SSRF_DIRECT_IP):
        fake.url_answer = _weknora_error(400, message)
        r = client.post("/v1/kbs/wk_kb1/documents/url", json={"url": "http://127.0.0.1:8080/healthz"})
        assert r.status_code == 400
        assert r.json()["error"] == {"code": "url_not_allowed", "message": "不允许导入内部或私有地址"}
    # WeKnora's own service-level check answers a bare 500
    fake.url_answer = _weknora_error(500, "invalid URL")
    r = client.post("/v1/kbs/wk_kb1/documents/url", json={"url": "https://intranet.example.com/"})
    assert r.status_code == 400 and "不允许导入内部或私有地址" in r.json()["error"]["message"]
    fake.url_answer = _weknora_error(
        400,
        "URL 未通过安全校验：SSRF validation failed: DNS resolution failed for hostname "
        "nowhere.example.com: cannot verify if it resolves to safe IP",
    )
    r = client.post("/v1/kbs/wk_kb1/documents/url", json={"url": "https://nowhere.example.com/"})
    assert r.status_code == 400 and r.json()["error"]["message"] == "无法解析网址中的域名，请检查网址"


def test_url_import_still_works_and_other_errors_lose_addresses(client, fake):
    doc = client.post("/v1/kbs/wk_kb1/documents/url", json={"url": " https://www.example.com/a "}).json()
    assert doc["id"] == "wk_k7" and fake.calls[-1][2]["body"]["url"] == "https://www.example.com/a"
    fake.url_answer = _weknora_error(503, "upstream 192.0.2.15:8080 unavailable")
    r = client.post("/v1/kbs/wk_kb1/documents/url", json={"url": "https://www.example.com/b"})
    assert r.status_code == 502 and "192.0.2.15" not in r.text  # NOSONAR(S1313) RFC 5737 documentation address


def test_failed_url_documents_hide_the_address_they_tried(client, fake):
    fake.docs = [
        {
            **fake.doc,
            "type": "url",
            "source": "https://www.example.com/",
            "parse_status": "failed",
            "error_message": "2026-01-01 10:20:30 fetch failed: dial tcp 192.0.2.15:443, [2001:db8::15]:443: "
            "connection refused",
        }
    ]
    error = client.get("/v1/kbs/wk_kb1/documents").json()["items"][0]["error_message"]
    assert "192.0.2.15" not in error and "2001:db8" not in error  # NOSONAR(S1313) RFC 5737 / RFC 3849 addresses
    assert error.startswith("2026-01-01 10:20:30 fetch failed") and "connection refused" in error


def test_stitch_drops_the_table_header_repeated_on_continued_chunks():
    head = "| 日期 | 价格 |\n| --- | --- |\n"
    rows1 = "| 2021-01-01 | 1 |\n| 2021-01-02 | 2 |\n"
    rows2 = "| 2021-01-03 | 3 |\n"
    text = head + rows1 + rows2
    a = len(head + rows1)
    chunks = [
        {"chunk_index": 0, "content": head + rows1, "start_at": 0, "end_at": a},
        {"chunk_index": 1, "content": head + rows2, "start_at": a, "end_at": len(text)},
    ]
    assert stitch(chunks) == text
    # overlapping continuation: the header and the overlap both go
    overlap = [
        {"chunk_index": 0, "content": head + rows1, "start_at": 0, "end_at": a},
        {
            "chunk_index": 1,
            "content": head + "| 2021-01-02 | 2 |\n" + rows2,
            "start_at": a - len("| 2021-01-02 | 2 |\n"),
            "end_at": len(text),
        },
    ]
    assert stitch(overlap) == text
    # extra text that is not table rows is kept (joined as before)
    odd = [
        {"chunk_index": 0, "content": "甲\n", "start_at": 0, "end_at": 2},
        {"chunk_index": 1, "content": "前言\n乙", "start_at": 2, "end_at": 3},
    ]
    assert stitch(odd) == "甲\n\n\n前言\n乙"


def test_search_puts_passages_with_the_identifier_first(client, fake):
    # WeKnora's own ranking misses the identifier; the adapter scans the parsed text for it
    text = "# 合成异常记录\n\n第 1 行无关。\n错误码 E-0x1F3A 表示电池容量衰减超限。\n结尾。"
    fake.docs = [
        fake.doc,
        {**fake.doc, "id": "k5", "title": "异常记录", "file_name": "c32.md", "parse_status": "completed"},
    ]
    fake.extra_chunks["k5"] = [{"id": "c50", "chunk_index": 0, "content": text, "start_at": 0, "end_at": len(text)}]
    data = client.post(
        "/v1/search", json={"query": "E-0x1F3A 是什么错误", "kb_ids": ["wk_kb1"], "top_k": 5, "include_wiki": False}
    ).json()
    first = data["items"][0]
    assert first["doc_id"] == "wk_k5" and "E-0x1F3A" in first["content"] and first["matched_by"] == ["exact"]
    assert (
        first["line_start"] == 1
        and first["content"].startswith("# 合成异常记录")
        and data["items"][1]["doc_id"] == "wk_k1"
    )
    scores = [h["score"] for h in data["items"]]
    assert scores == sorted(scores, reverse=True)  # best-first even after the exact matches moved up
    # a query without an identifier is left as WeKnora ranked it
    plain = client.post("/v1/search", json={"query": "出口压力", "kb_ids": ["wk_kb1"], "include_wiki": False}).json()
    assert [h["doc_id"] for h in plain["items"]] == ["wk_k1"] and "matched_by" not in plain["items"][0]


def test_documents_carry_their_chunk_count_once_counted(client, fake):
    # real WeKnora knowledge bases carry no chunk total: the knowledge-base view starts the background
    # count per document, and the document list then has it
    fake.kb = {**fake.kb, "chunk_count": 0, "processing_count": 0}
    fake.doc = {**fake.doc, "parse_status": "completed", "updated_at": "2026-01-01T00:00:00Z"}
    fake.docs = [fake.doc]
    client.get("/v1/kbs/wk_kb1")
    for _ in range(50):
        items = client.get("/v1/kbs/wk_kb1/documents").json()["items"]
        if items[0]["chunk_count"] is not None:
            break
        time.sleep(0.05)
    assert items[0]["chunk_count"] == 3
    assert client.get("/v1/documents/wk_k1").json()["chunk_count"] == 3


# ---- folders (contract 9.8) ------------------------------------------------------------------


def _folder_docs(fake) -> None:
    fake.docs = [
        {**fake.doc, "id": "k1", "folder_path": "规程/一次网", "parse_status": "completed", "created_at": "2026-01-03"},
        {
            **fake.doc,
            "id": "k2",
            "folder_path": "规程",
            "parse_status": "pending",
            "file_type": "DOCX",
            "created_at": "2026-01-02",
        },
        {**fake.doc, "id": "k3", "folder_path": "", "parse_status": "failed", "created_at": "2026-01-01"},
    ]


def test_folders_are_declared_and_counted_from_the_document_list(client, fake):
    assert {"folders", "folders.delete"} <= set(client.get("/v1/capabilities").json()["features"])
    _folder_docs(fake)
    items = client.get("/v1/kbs/wk_kb1/folders").json()["items"]
    assert [(i["path"], i["documents"]) for i in items] == [("规程", 2), ("规程/一次网", 1)]
    assert [item["first_uploaded_at"][:10] for item in items] == ["2026-01-02", "2026-01-03"]
    top = items[0]
    assert (top["completed"], top["processing"], top["queued"], top["failed"]) == (1, 1, 1, 0)
    assert top["file_types"] == {"pdf": 1, "docx": 1}


def _listed_ids(response) -> list[str]:
    return [d["id"] for d in response.json()["items"]]


def test_document_list_filters_by_folder_and_level(client, fake):
    _folder_docs(fake)
    assert _listed_ids(client.get("/v1/kbs/wk_kb1/documents", params={"folder": "/规程/"})) == ["wk_k1", "wk_k2"]
    this_level = client.get("/v1/kbs/wk_kb1/documents", params={"folder": "规程", "recursive": "false"})
    assert _listed_ids(this_level) == ["wk_k2"]
    assert _listed_ids(client.get("/v1/kbs/wk_kb1/documents", params={"recursive": "false"})) == ["wk_k3"]
    # a status filter on a folder looks through its subfolders too
    assert _listed_ids(client.get("/v1/kbs/wk_kb1/documents", params={"folder": "规程", "status": "completed"})) == [
        "wk_k1"
    ]


def test_folder_delete_removes_every_document_below_it(client, fake):
    _folder_docs(fake)
    assert client.delete("/v1/kbs/wk_kb1/folders", params={"path": "规程"}).status_code == 204
    sent = [c for c in fake.calls if c[:2] == ("POST", "/knowledge/batch-delete")]
    assert [c[2]["body"] for c in sent] == [{"kb_id": "kb1", "ids": ["k1", "k2"]}]
    assert any(c[:2] == ("POST", "/knowledge/k2/cancel-parse") for c in fake.calls)
    assert client.delete("/v1/kbs/wk_kb1/folders", params={"path": "别处"}).status_code == 404
    assert client.delete("/v1/kbs/wk_kb1/folders", params={"path": "a/../b"}).status_code == 400


def test_accepted_deletes_disappear_from_all_counters_before_native_cleanup_finishes(client, fake):
    _folder_docs(fake)
    assert client.delete("/v1/kbs/wk_kb1/folders", params={"path": "规程"}).status_code == 204
    # Upstream fixture deliberately keeps the rows, like WeKnora's asynchronous maintenance queue.
    assert len(fake.docs) == 3
    value = client.get("/v1/kbs/wk_kb1/folders").json()
    assert value["items"] == []
    assert value["stats"]["documents"] == 1 and value["stats"]["failed"] == 1
    assert client.get("/v1/kbs/wk_kb1/documents").json()["total"] == 1
    assert client.get("/v1/kbs/wk_kb1").json()["stats"]["documents"] == 1
    assert client.get("/v1/documents/wk_k1").status_code == 404
    assert client.get("/v1/documents/wk_k1/chunks").status_code == 404
    assert client.post("/v1/documents/wk_k1/reprocess").status_code == 404


def test_kb_delete_does_not_scan_or_cancel_every_document(client, fake):
    fake.calls.clear()
    assert client.delete("/v1/kbs/wk_kb1").status_code == 204
    assert any(call[:2] == ("DELETE", "/knowledge-bases/kb1") for call in fake.calls)
    assert not any(call[1].endswith("/knowledge") or call[1].endswith("/cancel-parse") for call in fake.calls)


def test_large_folder_delete_submits_bounded_batches_and_keeps_other_folders(client, fake):
    fake.docs = [{**fake.doc, "id": f"synthetic_{i}", "folder_path": "synthetic/folder", "parse_status": "completed"}
                 for i in range(405)] + [{**fake.doc, "id": "outside", "folder_path": "other"}]
    assert client.delete("/v1/kbs/wk_kb1/folders", params={"path": "synthetic"}).status_code == 204
    batches = [call[2]["body"]["ids"] for call in fake.calls if call[:2] == ("POST", "/knowledge/batch-delete")]
    assert [len(batch) for batch in batches] == [200, 200, 5]
    assert "outside" not in {doc for batch in batches for doc in batch}


def test_deleting_in_progress_document_cancels_before_submitting_cleanup(client, fake):
    fake.doc = {**fake.doc, "parse_status": "processing"}
    assert client.delete("/v1/documents/wk_k1").status_code == 204
    mutations = [(method, path) for method, path, _ in fake.calls if method != "GET"]
    assert mutations == [("POST", "/knowledge/k1/cancel-parse"), ("DELETE", "/knowledge/k1")]


def test_queued_documents_are_counted_on_their_own(client, fake):
    _folder_docs(fake)
    assert client.get("/v1/kbs/wk_kb1").json()["stats"]["queued"] == 1


def test_search_hits_carry_their_documents_folder(client, fake):
    _folder_docs(fake)
    fake.doc = fake.docs[0]
    hit = client.post("/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "include_wiki": False}).json()[
        "items"
    ][0]
    assert hit["doc_id"] == "wk_k1" and hit["folder_path"] == "规程/一次网"


# ---- search options, trace, hit routes and lines -------------------------------------------


def _sent_search(fake) -> dict:
    return [c for c in fake.calls if c[1] == "/knowledge-search"][-1][2]["body"]


def _search(client, **body) -> dict:
    return client.post("/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "include_wiki": False, **body}).json()


def test_search_options_default_to_weknoras_retrieval_settings(client, fake):
    fake.retrieval_config = {**fake.retrieval_config, "vector_threshold": 0.4}
    fake.models.append({"id": "m2", "type": "Rerank", "status": "active"})
    caps = client.get("/v1/capabilities").json()
    assert "search.options" in caps["features"]
    props = caps["search_options_schema"]["properties"]
    # an unset keyword threshold is WeKnora's own default
    assert {k: v["default"] for k, v in props.items()} == {
        "rerank_enabled": True,
        "vector_threshold": 0.4,
        "keyword_threshold": 0.3,
    }
    assert (props["vector_threshold"]["minimum"], props["vector_threshold"]["maximum"]) == (0, 1)
    fake.retrieval_config = {**fake.retrieval_config, "vector_threshold": 0.6}
    client.get("/v1/capabilities")
    assert sum(c[1] == "/tenants/kv/retrieval-config" for c in fake.calls) == 1


def test_search_option_defaults_without_a_rerank_model_or_settings(client, fake):
    # no rerank model and none named: WeKnora searches without reranking
    props = client.get("/v1/capabilities").json()["search_options_schema"]["properties"]
    assert (props["rerank_enabled"]["default"], props["vector_threshold"]["default"]) == (False, 0.15)


def test_search_option_defaults_survive_an_unreadable_setting(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("WEKNORA_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("WEKNORA_ADAPTER_KEY", "adapter-key")
    client_mod.get_settings.cache_clear()
    fake.retrieval_config = httpx.Response(500, json={"success": False, "error": {"code": 1, "message": "down"}})
    weknora = WeKnora(httpx.AsyncClient(base_url="https://wk.example.com/api/v1", transport=httpx.MockTransport(fake)))
    with TestClient(create_app(weknora), headers={"Authorization": "Bearer adapter-key"}) as c:
        props = c.get("/v1/capabilities").json()["search_options_schema"]["properties"]
    assert {k: v["default"] for k, v in props.items()} == {
        "rerank_enabled": False,
        "vector_threshold": 0.15,
        "keyword_threshold": 0.3,
    }
    client_mod.get_settings.cache_clear()


def test_search_sends_only_the_options_the_caller_set(client, fake):
    _search(client)
    assert not {"vector_threshold", "keyword_threshold", "rerank"} & set(_sent_search(fake))
    _search(client, options={"vector_threshold": 0.4, "keyword_threshold": None, "rerank_enabled": False, "mode": "x"})
    sent = _sent_search(fake)
    assert sent["vector_threshold"] == 0.4 and sent["rerank"] == {"enabled": False} and "keyword_threshold" not in sent
    # the request's own rerank switch wins
    _search(client, options={"rerank_enabled": False, "keyword_threshold": 0}, rerank=True)
    assert _sent_search(fake)["rerank"] == {"enabled": True} and _sent_search(fake)["keyword_threshold"] == 0.0
    for options in (
        {"vector_threshold": 1.5},
        {"keyword_threshold": "abc"},
        {"vector_threshold": True},
        {"rerank_enabled": "yes"},
    ):
        r = client.post("/v1/search", json={"query": "压力", "options": options})
        assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request", options


def test_search_trace_holds_only_what_weknora_tells(client, fake):
    assert "trace" not in _search(client)
    data = client.post("/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "trace": True}).json()
    trace = data["trace"]
    # fused is the candidate count of WeKnora's rerank stage; the wiki search found one page
    assert trace["counts"] == {"fused": 50, "selected": 1, "wiki_keyword": 1, "returned": 2}
    assert trace["reranked"] is False and isinstance(trace["elapsed_ms"], float)
    # with rerank off WeKnora reports the result count as candidates: no fused count then
    fake.search_meta = {"rerank": {"applied": False, "outcome": "disabled", "candidate_count": 1, "result_count": 1}}
    counts = _search(client, trace=True, options={"rerank_enabled": False})["trace"]["counts"]
    assert counts == {"selected": 1, "returned": 1}
    fake.search_meta = {"rerank": {"applied": True, "outcome": "ok", "candidate_count": 30, "result_count": 1}}
    assert _search(client, trace=True)["trace"]["reranked"] is True
    counts = _search(client, query="E-0x1F3A 是什么", trace=True)["trace"]["counts"]
    assert counts["exact"] == 0 and counts["fused"] == 30


def test_hits_name_the_route_that_found_them(client, fake):
    question = {"generated_questions": [{"id": "q1", "question": "出口压力低到多少会停机？"}]}
    fake.hits = [
        {**fake.hits[0], "id": "c1", "match_type": 0, "score": 0.9},
        {**fake.hits[0], "id": "c2", "match_type": 1, "score": 0.8},
        {
            **fake.hits[0],
            "id": "c3",
            "match_type": 0,
            "score": 0.7,
            "chunk_metadata": question,
            "matched_content": "泵手册\n出口压力低到多少会停机？",
        },
        # a parent chunk returned for its matched child names no leg
        {**fake.hits[0], "id": "c4", "match_type": 4, "score": 0.6},
    ]
    items = client.post("/v1/search", json={"query": "压力", "kb_ids": ["wk_kb1"], "top_k": 8}).json()["items"]
    routes = {h["chunk_id"]: h.get("matched_by") for h in items}
    assert routes == {
        "wk_c1": ["vector"],
        "wk_c2": ["keyword"],
        "wk_c3": ["question", "vector"],
        "wk_c4": None,
        "wk_w1": ["keyword", "wiki"],
    }


def test_identifier_hits_keep_their_leg(client, fake):
    fake.hits = [{**fake.hits[0], "content": "错误码 E-0x1F3A 表示超限", "match_type": 1}]
    hit = _search(client, query="E-0x1F3A 是什么")["items"][0]
    assert hit["matched_by"] == ["exact", "keyword"]


def test_hits_without_a_page_get_their_l1_line(client, fake):
    def hit(chunk: str, start: int, end: int, **extra) -> dict:
        return {
            **fake.hits[0],
            "id": chunk,
            "content": TEXT[start:end],
            "start_at": start,
            "end_at": end,
            "source_locators": [],
            **extra,
        }

    fake.hits = [
        hit("c1", 16, 44, score=0.9),
        # WeKnora merged two neighbouring chunks into one hit
        hit("c0", 0, 44, score=0.8),
        hit("c2", 40, len(TEXT), score=0.7, source_locators=[{"type": "pdf", "page": 3}]),
        {**hit("c5", 16, 44, score=0.6), "start_at": 0, "end_at": 28},
        {**hit("s1", 0, 0, score=0.5), "content": "文档摘要"},
    ]
    items = _search(client, top_k=8)["items"]
    lines = {h["chunk_id"]: h["line_start"] for h in items}
    # a page-located hit, and offsets that do not point at the hit's own text, stay null
    assert lines == {"wk_c1": 3, "wk_c0": 1, "wk_c2": None, "wk_c5": None, "wk_s1": None}


def test_hits_with_a_page_do_not_read_the_document(client, fake):
    fake.hits = [{**fake.hits[0], "start_at": 16, "end_at": 44}]
    assert _search(client)["items"][0]["line_start"] is None
    assert not any(c[1].startswith("/chunks/") for c in fake.calls)


# ---- wiki page links and sources -----------------------------------------------------------


def test_wiki_page_links_carry_titles_and_types(client, fake):
    fake.wiki_page = {**fake.wiki_page, "out_links": ["concept/pressure", "gone"]}
    fake.wiki_graph = {
        "nodes": [
            {"slug": "entity/pump", "title": "循环泵", "page_type": "entity"},
            {"slug": "concept/pressure", "title": "出口压力", "page_type": "synthesis"},
            {"slug": "index", "title": "目录", "page_type": "index"},
        ],
        "edges": [],
    }
    page = client.get("/v1/kbs/wk_kb1/wiki/page", params={"slug": "entity/pump"}).json()
    assert page["links_to"] == [
        {"slug": "concept/pressure", "title": "出口压力", "page_type": "concept"},
        {"slug": "gone", "title": "gone", "page_type": None},
    ]
    assert page["linked_from"] == [{"slug": "index", "title": "目录", "page_type": "index"}]
    graph = [c for c in fake.calls if c[1] == "/knowledgebase/kb1/wiki/graph"]
    assert (
        len(graph) == 1 and graph[0][2]["params"]["mode"] == "ego" and graph[0][2]["params"]["center"] == "entity/pump"
    )
    assert "index" in graph[0][2]["params"]["types"].split(",")


def test_wiki_page_links_fall_back_when_the_graph_fails(client, fake):
    fake.wiki_graph = httpx.Response(500, json={"error": "boom"})
    page = client.get("/v1/kbs/wk_kb1/wiki/page", params={"slug": "entity/pump"}).json()
    assert page["links_to"] == [{"slug": "concept/pressure", "title": "concept/pressure", "page_type": None}]
    assert page["linked_from"] == [{"slug": "index", "title": "索引", "page_type": None}]


def test_wiki_sources_carry_their_folder(client, fake, monkeypatch):
    from weknora_adapter import app as app_mod

    fake.doc = {**fake.doc, "folder_path": "/手册/泵/"}
    fake.docs = [fake.doc]
    fake.wiki_page = {**fake.wiki_page, "source_refs": [" k1 | 泵手册 ", "missing|旧文档", "k1"]}
    page = client.get("/v1/kbs/wk_kb1/wiki/page", params={"slug": "entity/pump"}).json()
    assert page["sources"] == [
        {"id": "wk_k1", "title": "泵手册", "file_name": "pump.pdf", "folder_path": "手册/泵"},
        {"id": "wk_missing", "title": "旧文档", "file_name": None, "folder_path": None},
        {"id": "wk_k1", "title": "泵手册", "file_name": "pump.pdf", "folder_path": "手册/泵"},
    ]
    assert page["source_doc_ids"] == ["wk_k1", "wk_missing", "wk_k1"]
    # many sources are looked up in the document list instead of one by one
    monkeypatch.setattr(app_mod, "WIKI_SOURCE_LOOKUPS", 1)
    fake.calls.clear()
    page = client.get("/v1/kbs/wk_kb1/wiki/page", params={"slug": "entity/pump"}).json()
    assert [s["folder_path"] for s in page["sources"]] == ["手册/泵", None, "手册/泵"]
    assert not any(c[1].startswith("/knowledge/") for c in fake.calls)
