"""Gateway and DA adapter in one ASGI process. All data and external services are synthetic."""

import json
import secrets
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from conftest import auth
from test_end_user_authz import _mcp
from test_enterprise import create, delegated, enterprise
from test_trust import as_user, token


def test_da_model_inputs_and_sources_are_filtered_together(enterprise, monkeypatch):
    build, policy, providers = enterprise
    dap = providers["dap"]
    dap.features.append("wiki.read")
    with build() as client:
        kb = create(client)
        dap.docs["dap_d1"].update(title="visible", file_name="visible.md", summary="visible",
                                  _l1="# visible\n\nsample visible")
        dap.docs["dap_d2"] = dict(dap.docs["dap_d1"], id="dap_d2", title="excluded", file_name="excluded.md",
                                  summary="excluded", _l1="# excluded\n\nsample excluded")
        policy.documents[kb, "dap_d2"] = "excluded.md"
        actor = ("org_a", "operator_b")
        policy.viewers.add((actor, kb))
        # Configuration still cannot grant visibility into a detached document or linked wiki.
        policy.permissions[actor, kb] = {"kb.configure"}
        policy.detached.add("dap_d2")
        view = delegated("operator_b")
        handle = dap.handle
        wiki_path = f"/v1/kbs/{kb}/wiki/page"

        def mixed(req):
            if req.url.path == wiki_path:
                slug = req.url.params["slug"]
                sources = ["dap_d1", "dap_d2"] if slug == "mixed" else ["dap_d1"]
                return dap._json({"kb_id": kb, "slug": slug, "source_doc_ids": sources,
                                  "content": "visible" if slug == "valid" else "excluded",
                                  "links_to": [{"slug": "mixed", "title": "excluded"}] if slug == "linked" else []})
            if req.url.path != "/v1/search":
                return handle(req)
            hit = handle(req).json()["items"][0]
            wiki = dict(hit, doc_id=None, chunk_type="wiki_page", wiki_type="concept", wiki_sources=[])
            return dap._json({"items": [
                dict(hit, doc_id="dap_d2", content="excluded", anchor_id="dap_d2:paragraph:0"),
                dict(wiki, wiki_slug="mixed", content="excluded"),
                dict(wiki, wiki_slug="linked", content="excluded"),
                dict(wiki, wiki_slug="valid", content="visible"),
                dict(hit, anchor_id="dap_d1:paragraph:0"),
                dict(hit, doc_id=None, content="excluded"),
            ], "warnings": ["excluded"], "trace": {"text": "excluded"}})

        monkeypatch.setattr(dap, "handle", mixed)
        hits = client.post("/v1/search", headers=view, json={"query": "sample", "trace": True})
        assert hits.status_code == 200 and "excluded" not in hits.text
        assert [h["doc_id"] for h in hits.json()["items"]] == [None, "dap_d1"]
        assert hits.json()["items"][0]["wiki_sources"] == ["dap_d1"]
        assert [b["doc_ids"] for p, b in policy.calls if p.endswith("/check")] == [["dap_d1", "dap_d2"]]
        grep = client.post("/v1/grep", headers=view, json={"pattern": "sample"}).json()
        assert grep["total_matches"] == grep["total_documents"] == 1 and "excluded" not in str(grep)
        for slug in ("mixed", "linked"):
            assert client.get(wiki_path, params={"slug": slug}, headers=view).status_code == 404
        assert client.get(wiki_path, params={"slug": "valid"}, headers=view).json()["content"] == "visible"
        mcp = as_user(token("operator_b", "org_a"), "mcp-key")
        for method, params in (
            ("list_documents", {"kb_id": kb}), ("search_knowledge", {"query": "sample"}),
            ("search_wiki", {"query": "sample"}), ("grep_documents", {"pattern": "sample"}),
            ("read_document", {"doc_id": "dap_d1"}), ("read_wiki_page", {"kb_id": kb, "slug": "valid"}),
        ):
            result = _mcp(client, mcp, method, **params)
            assert "visible" in result.text and "excluded" not in result.text, method
        for method, params in (
            ("read_document", {"doc_id": "dap_d2"}), ("show_source", {"doc_id": "dap_d2", "chunk_seq": 1}),
            ("read_wiki_page", {"kb_id": kb, "slug": "mixed"}),
        ):
            result = _mcp(client, mcp, method, **params)
            assert "excluded" not in result.text and policy.events[-1]["result"] == "denied"
        sid = "engine:sample"
        binding = delegated("operator_b", session=sid, actor="agent:deepanalyze", engine_binding=True)
        assert client.put(f"/v1/trust/sessions/{sid}", headers=binding).status_code == 200
        tool = {**auth("da-key"), "X-Session-Id": sid, "X-Tenant-Id": "engine", "X-Kb-Scope": kb}
        for method, params in (
            ("kb_search", {"query": "sample", "linkedFrom": f"wiki:{kb}/linked"}),
            ("doc_grep", {"pattern": "sample"}), ("expand", {"docIds": ["dap_d2", "dap_d1"]}),
            ("wiki_browse", {"kbId": kb}), ("wiki_browse", {"kbId": kb, "listDocuments": True}),
        ):
            start = len(policy.calls)
            result = client.post(f"/v1/tools/{method}", headers=tool, json=params)
            assert "visible" in result.text and "excluded" not in result.text, method
            if method == "expand":
                checked = [b["doc_ids"] for path, b in policy.calls[start:] if path.endswith("/check")]
                assert checked == [["dap_d2", "dap_d1"]]
                assert "error" in result.json()["results"][0]
        policy.detached.add("dap_d1")
        assert client.post("/v1/tools/kb_search", headers=tool, json={"query": "sample"}).json() == []
        assert client.post("/v1/tools/expand", headers=tool, json={"docId": "dap_d1"}).status_code == 404
        assert "visible" not in _mcp(client, mcp, "search_knowledge", query="sample").text
        assert client.get("/v1/evidence/dap_d1:p:1", headers=view).status_code == 404


def test_da_mismatched_references_are_denied(enterprise, monkeypatch):
    build, _, providers = enterprise
    dap = providers["dap"]
    with build() as client:
        create(client)
        handle = dap.handle

        def inconsistent(req):
            path = req.url.path
            anchor = "dap_other:p:1"
            if path.endswith("/chunks"):
                return dap._json({"items": [{"seq": 1, "anchor_id": anchor, "content": "excluded"}]})
            if path.endswith("/structure"):
                return dap._json({"anchors": [{"id": anchor}], "content": "excluded"})
            if path.startswith("/v1/evidence/"):
                return dap._json({"doc_id": "dap_d1", "kb_id": "dap_kb9", "anchor_id": anchor, "text": "excluded"})
            return handle(req)

        monkeypatch.setattr(dap, "handle", inconsistent)
        for path in ("/documents/dap_d1/chunks", "/documents/dap_d1/structure", "/evidence/dap_d1:p:1"):
            assert client.get(f"/v1{path}", headers=delegated()).status_code == 404
        headers = as_user(token("operator_a", "org_a"), "mcp-key")
        for reference in ({"anchor_id": "dap_d1:p:1"}, {"chunk_seq": 1}):
            result = _mcp(client, headers, "show_source", doc_id="dap_d1", **reference)
            assert "excluded" not in result.text and result.status_code == 404


class SyntheticPipeline:
    """The raw DA HTTP endpoints used by the real adapter in this test."""

    def __init__(self):
        self.calls = []
        self.docs = {}
        self.kb = {"id": "library", "name": "demo"}

    def __call__(self, request):
        path = request.url.path.removeprefix("/api/knowledge")
        self.calls.append((request.method, path))
        if path == "/kbs" and request.method == "POST":
            assert json.loads(request.content) == {"name": "demo", "description": "synthetic"}
            return httpx.Response(201, json=self.kb)
        if path == "/kbs":
            return httpx.Response(200, json={"knowledgeBases": [self.kb]})
        if path == "/kbs/library":
            if request.method == "PUT":
                self.kb.update(json.loads(request.content))
            return httpx.Response(200, json=self.kb)
        if path == "/kbs/library/documents":
            return httpx.Response(200, json={"documents": list(self.docs.values())})
        if path == "/kbs/library/upload":
            assert "dedupe" not in request.url.params and b'name="dedupe"' not in request.content
            index = len(self.docs) + 1
            doc_id, name = f"doc{index}", f"sample{index}.md"
            assert name.encode() in request.content and b"example" in request.content
            folder = "example" if index > 1 else ""
            self.docs[doc_id] = {"id": doc_id, "filename": name, "kb_id": "library", "file_type": "md",
                                 "file_size": 7, "folder_path": folder, "status": "uploaded"}
            return httpx.Response(201, json={"id": doc_id, "filename": name, "fileType": "md", "folderPath": folder})
        if path == "/kbs/library/process/doc2":
            assert request.url.params["force"] == "true"
            return httpx.Response(200, json={"documentId": "doc2", "status": "queued"})
        if path in {"/kbs/library/process-all", "/kbs/library/reindex"}:
            for doc in self.docs.values():
                doc.update(status="ready", updated_at=datetime.now(timezone.utc).isoformat())
            return httpx.Response(200, json={"queued": len(self.docs)})
        if path == "/library/expand":
            doc_id = json.loads(request.content)["docId"]
            return httpx.Response(200, json={"pageId": f"page-{doc_id}", "content": f"example {doc_id}"})
        if path.startswith("/kbs/library/pages/"):
            return httpx.Response(200, json={"pageType": "structure_md"})
        if path == "/search":
            assert request.url.params["kbIds"] == "library"
            results = []
            for doc_id, doc in self.docs.items():
                if doc["status"] == "ready":
                    results.append({
                        "kbId": "library", "docId": doc_id, "pageId": f"page-{doc_id}", "pageType": "structure_md",
                        "snippet": f"example {doc_id}", "score": 0.5, "anchorId": f"{doc_id}:paragraph:0",
                    })
            return httpx.Response(200, json={"results": results})
        if path.startswith("/kbs/library/documents/"):
            doc_id = path.split("/")[4]
            if request.method == "DELETE":
                self.docs.pop(doc_id)
                return httpx.Response(200, json={"deleted": True})
            if path.endswith("/status"):
                return httpx.Response(200, json=self.docs[doc_id])
            if path.endswith("/download"):
                return httpx.Response(200, content=b"example")
            if path.endswith("/original"):
                assert request.headers["range"] == "bytes=1-3"
                return httpx.Response(206, content=b"xam", headers={"Content-Range": "bytes 1-3/7"})
        if path == "/kbs/library/folder" and request.method == "DELETE":
            self.docs = {k: d for k, d in self.docs.items() if d["folder_path"] != request.url.params["path"]}
            return httpx.Response(200, json={"deleted": True})
        if "kb-adapter-probe" in path and path.endswith(("/original", "/folder", "/reindex", "/process-all")):
            return httpx.Response(404, json={"error": "Knowledge base not found"})
        return httpx.Response(404, json={"error": "Not found"})


async def test_gateway_with_real_da_adapter(enterprise, tmp_path, monkeypatch):
    pytest.importorskip("asyncpg", reason="the DA adapter requires asyncpg")
    service = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(service / "da-kb-adapter"))
    monkeypatch.syspath_prepend(str(service / "provider-kit"))
    from da_kb_adapter import app as adapter

    monkeypatch.setenv("DA_KB_ADAPTER_KEY", secrets.token_urlsafe())
    monkeypatch.setenv("DA_KB_ID_PREFIX", "dap_")
    monkeypatch.setenv("DA_KB_UPLOAD_DIR", str(tmp_path / "parts"))
    monkeypatch.setattr(adapter, "get_settings", adapter.Settings)
    pipeline = SyntheticPipeline()
    da = adapter.DaKb(httpx.AsyncClient(transport=httpx.MockTransport(pipeline), base_url="https://da.example.com"))
    app = adapter.create_app(da)
    build, policy, _ = enterprise
    policy.documents.clear()
    gateway = build(adapter=httpx.ASGITransport(app=app)).app
    owner = delegated()
    async with app.router.lifespan_context(app), gateway.router.lifespan_context(gateway), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway), base_url="https://gateway.example.com", headers=owner
    ) as client:
        created = await client.post("/v1/kbs", json={"name": "demo", "description": "synthetic", "backend": "dap"})
        assert created.status_code == 201
        kb = created.json()["id"]
        assert kb == "dap_library" and policy.owners[kb] == ("org_a", "operator_a")
        assert created.json()["space_id"] == "dap_default"
        path = f"/v1/kbs/{kb}"
        assert created.json()["access"]["actions"] == ["read", "download", "upload", "update", "delete", "config"]
        contributor = delegated("operator_c")
        permissions = policy.permissions[("org_a", "operator_c"), kb] = {"kb.upload"}
        first = await client.post(f"{path}/documents", files={"file": ("sample1.md", b"example", "text/markdown")})
        assert first.json()["parse_status"] == "pending"
        second = await client.post(f"{path}/documents/text", headers=contributor,
                                   json={"title": "sample2", "text": "example", "folder_path": "example",
                                         "id": "dap_user", "dedupe": True})
        assert second.json()["id"] == "dap_doc2"
        start = await client.post("/v1/uploads", headers=contributor,
                                  json={"kb_id": kb, "file_name": "sample3.md", "file_size": 7,
                                        "folder_path": "example", "dedupe": True})
        upload = f"/v1/uploads/{start.json()['upload_id']}"
        assert (await client.put(f"{upload}/parts/0", headers=contributor, content=b"example")).status_code == 200
        assert (await client.post(f"{upload}/complete", headers=contributor)).json()["id"] == "dap_doc3"
        assert policy.documents == {(kb, f"dap_doc{i}"): f"sample{i}.md" for i in (1, 2, 3)}
        assert (await client.get("/v1/documents/dap_doc2", headers=contributor)).status_code == 404
        permissions.clear()
        permissions.add("kb.configure")
        changed = await client.patch(path, headers=contributor, json={"name": "example", "description": "updated"})
        assert changed.json()["description"] == "updated" and pipeline.kb["name"] == "example"
        assert changed.json()["access"]["actions"] == ["config"] and changed.json()["stats"] == {}
        permissions.clear()
        permissions.update({"kb.view", "kb.retrieve", "kb.update"})
        assert (await client.post("/v1/documents/dap_doc2/reprocess", headers=contributor)).status_code == 200
        assert ("POST", "/kbs/library/process/doc2") in pipeline.calls
        for action in ("process_pending", "reindex"):
            job = (await client.post(f"{path}/actions/{action}", json={"params": {}})).json()["job"]
            assert job["kb_id"] == kb and job["id"].startswith("dap_")
            assert (await client.get(f"/v1/jobs/{job['id']}")).json()["status"] == "completed"
        assert ("POST", "/kbs/library/process-all") in pipeline.calls
        assert ("POST", "/kbs/library/reindex") in pipeline.calls
        docs = (await client.get(f"{path}/documents")).json()["items"]
        assert len(docs) == 3 and all(d["parse_status"] == "completed" and d["can_download"] for d in docs)
        reader = delegated("operator_b")
        grant = (("org_a", "operator_b"), kb, "dap_doc2")
        policy.grants[grant] = "reader"
        result = (await client.post("/v1/search", json={"query": "example", "top_k": 1}, headers=reader)).json()
        assert [d["doc_id"] for d in result["items"]] == ["dap_doc2"]
        assert result["items"][0]["anchor_id"] == "dap_doc2:paragraph:0"
        doc = "/v1/documents/dap_doc2"
        assert (await client.get(doc, headers=reader)).json()["can_download"]
        anchor = result["items"][0]["anchor_id"]
        chunks = (await client.get(f"{doc}/chunks", headers=reader)).json()
        structure = (await client.get(f"{doc}/structure", headers=reader)).json()
        assert chunks["items"][0]["anchor_id"] == structure["anchors"][0]["id"] == anchor
        assert (await client.get(f"/v1/evidence/{anchor}", headers=reader)).json()["text"] == "example doc2"
        assert (await client.get(f"{doc}/file", headers=reader)).content == b"example"
        part = await client.get(f"{doc}/file", headers={**reader, "Range": "bytes=1-3"})
        assert part.status_code == 206 and part.content == b"xam" and part.headers["content-range"] == "bytes 1-3/7"
        assert (await client.get(f"{doc}/export/md", headers=reader)).text == "example doc2"
        policy.grants[grant] = "viewer"
        assert (await client.get(f"{doc}/file", headers=reader)).status_code == 404
        assert (await client.get(f"{doc}/export/md", headers=reader)).status_code == 404
        assert (await client.get(f"{doc}/content", headers=reader)).text == "example doc2"
        permissions.remove("kb.update")
        permissions.add("kb.remove_document")
        assert (await client.delete("/v1/documents/dap_doc1", headers=contributor)).status_code == 204
        assert (kb, "dap_doc1") not in policy.documents
        assert (await client.delete(f"{path}/folders", params={"path": "example"})).status_code == 204
        assert not policy.documents and not pipeline.docs
