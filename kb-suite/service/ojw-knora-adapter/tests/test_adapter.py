from __future__ import annotations

import json
import os
import secrets

import httpx
import pytest
from fastapi.testclient import TestClient

from ojw_knora_adapter import client as client_mod
from ojw_knora_adapter import app as app_module
from ojw_knora_adapter import mapping
from ojw_knora_adapter.app import create_app
from ojw_knora_adapter.client import Ojw, TokenFile

# synthetic text and layout: chunk windows of 20 characters overlapping by 4 (step 16)
TEXT = "第一节 循环泵巡检。\n第二节 出口压力低于 0.3 MPa 联锁停机。\n第三节 每班记录。"
SIZE, OVERLAP = 20, 4
LAYOUT = {
    "kind": "pdf",
    "segments": [
        {"start": 0, "end": 11, "page": 1, "method": "text"},
        {"start": 11, "end": len(TEXT), "page": 2, "method": "ocr", "bbox": [72.0, 140.5, 520.0, 188.0], "unit": "pt"},
    ],
}
PDF = b"%PDF-1.4 synthetic original"


def ok(data, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"data": data, "request_id": "r"})


def fail(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": code}, "request_id": "r"})


def kb(kb_id: str, name: str, **extra) -> dict:
    return {"id": kb_id, "name": name, "owner_workspace_id": "ws1", "kind": "document", "revision": 3,
            "description": "", "state": "active", "chunk_size": SIZE, "chunk_overlap": OVERLAP, **extra}


class FakeOjw:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, dict]] = []
        # test credentials are made per run; tokens of one length so a rotation keeps the file size
        self.token = secrets.token_hex(8)
        self.adapter_key = secrets.token_hex(8)
        self.kbs = {"kb1": kb("kb1", "泵站库"), "kbfaq": kb("kbfaq", "问答", kind="faq"),
                    "kbgone": kb("kbgone", "删除中", state="deleting")}
        self.docs = {
            "d1": {"id": "d1", "name": "泵手册.pdf", "kb_id": "kb1", "state": "active", "active_version_id": "v1",
                   "active_build_id": "b1", "folder_id": "f2", "tags": ["设备"], "revision": 2,
                   "processing": {"state": "succeeded", "error_code": None}},
            "d2": {"id": "d2", "name": "排队中.md", "kb_id": "kb1", "state": "active", "active_version_id": None,
                   "active_build_id": None, "folder_id": None, "processing": {"state": "queued"}, "revision": 1},
        }
        self.contents = {("d1", "b1"): {"document_id": "d1", "version_id": "v1", "build_id": "b1", "text": TEXT,
                                        "layout": LAYOUT}}
        self.evidence = {"e1": {"evidence_id": "e1", "document_id": "d1", "document_version_id": "v1",
                                "build_id": "b1", "kb_id": "kb1", "title": "泵手册.pdf", "text": TEXT[20:30],
                                "source_locator": {"kind": "pdf", "start": 20, "end": 30, "pages": [2],
                                                   "regions": [{"page": 2, "bbox": [72.0, 140.5, 520.0, 188.0],
                                                                "unit": "pt"}]},
                                "historical": False, "original_artifact_id": "a1"}}
        self.artifacts = {"a1": PDF}
        self.uploads: dict[str, dict] = {}
        self.folders = [{"id": "f1", "name": "设备", "parent_id": None}, {"id": "f2", "name": "泵", "parent_id": "f1"}]
        self.move_error: str | None = None
        self.search_hits = [self.evidence["e1"] | {"score": 0.8}]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.headers.get("content-type", "").startswith("application/json") \
            and request.content else {}
        self.calls.append((method, path, body, dict(request.headers)))
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return fail(401, "UNAUTHENTICATED")
        parts = path.strip("/").split("/")[1:]
        if parts == ["me"]:
            return ok({"supported_formats": [".pdf", ".md", ".txt", ".docx"]})
        if parts == ["workspaces"]:
            return ok([{"id": "ws1", "name": "空间", "role": "admin"}])
        if parts == ["kbs"] and method == "GET":
            return ok(list(self.kbs.values()))
        if parts == ["kbs"] and method == "POST":
            self.kbs["kb9"] = kb("kb9", body["name"], revision=1)
            return ok({"id": "kb9"}, 201)
        if parts[0] == "kbs":
            item = self.kbs.get(parts[1])
            if item is None:
                return fail(404, "RESOURCE_NOT_FOUND")
            if len(parts) == 2 and method == "GET":
                return ok(item)
            if len(parts) == 2 and method == "PATCH":
                item.update(body)
                item["revision"] += 1
                return ok(item)
            if parts[2:] == ["documents"] and method == "GET":
                return ok([d for d in self.docs.values() if d["kb_id"] == parts[1]])
            if parts[2:] == ["documents"] and method == "POST":
                return self._created(parts[1], body["source"]["name"], body["source"]["text"].encode(),
                                     body.get("folder_id"))
            if parts[2:] == ["folders"] and method == "GET":
                return ok(self.folders)
            if parts[2:] == ["folders"] and method == "POST":
                folder = {"id": f"f{len(self.folders) + 1}", "name": body["name"], "parent_id": body.get("parent_id")}
                self.folders.append(folder)
                return ok({"id": folder["id"]}, 201)
            if parts[2:] == ["document-batches"]:
                item = body["items"][0]
                doc = self.docs[item["document_id"]]
                if self.move_error or doc["revision"] != item["revision"]:
                    result = {"document_id": doc["id"], "state": "failed",
                              "error_code": self.move_error or "REVISION_CONFLICT"}
                else:
                    doc["folder_id"] = body["options"]["folder_id"]
                    doc["revision"] += 1
                    result = {"document_id": doc["id"], "state": "succeeded", "revision": doc["revision"]}
                return ok({"id": "batch1", "state": "completed", "results": [result]})
            if parts[2:] == ["uploads"]:
                self.uploads["u1"] = {"kb": parts[1], "name": body["name"], "size": body["size"]}
                return ok({"id": "u1", "expires_at": 0}, 201)
            if parts[2:] == ["deletion"]:
                item["state"] = "deleting"
                return ok({"state": "deleting"}, 202)
        if parts[0] == "uploads":
            session = self.uploads[parts[1]]
            if len(parts) == 2:
                return ok({"stage": "awaiting_completion" if "data" in session else "awaiting_content"})
            if parts[2] == "content":
                session["data"] = request.content
                return ok({"received_bytes": len(request.content)})
            return self._created(session["kb"], session["name"], session["data"], request.url.params.get("folder_id"))
        if parts[0] == "documents":
            doc = self.docs.get(parts[1])
            if doc is None:
                return fail(404, "RESOURCE_NOT_FOUND")
            if len(parts) == 2 and method == "GET":
                return ok(doc)
            if len(parts) == 2 and method == "DELETE":
                del self.docs[parts[1]]
                return ok({"state": "deleting"}, 202)
            if parts[2] == "content":
                build = request.url.params.get("build_id") or doc["active_build_id"]
                found = self.contents.get((parts[1], build))
                return ok(found) if found else fail(404, "RESOURCE_NOT_FOUND")
            if parts[2] == "builds" and parts[4] == "recipe":
                return ok({"config": {"chunk_size": SIZE, "chunk_overlap": OVERLAP}})
            if parts[2] == "versions":
                return ok([{"id": "v1", "created_at": 1767225600.0}])
            if parts[2] == "rebuild":
                return ok({"job_id": "j"}, 202)
        if parts[0] == "jobs" and parts[2:] == ["retry"]:
            doc = next(d for d in self.docs.values() if (d.get("processing") or {}).get("id") == parts[1])
            if body["document_revision"] != doc["revision"]:
                return fail(412, "REVISION_CONFLICT")
            doc["processing"] |= {"state": "queued", "error_code": None, "fence": doc["processing"]["fence"] + 1}
            return ok({"state": "queued"}, 202)
        if parts == ["search"]:
            return ok([h for h in self.search_hits if h["kb_id"] in body["kb_ids"]])
        if parts[0] == "evidence":
            item = self.evidence.get(parts[1])
            return ok(item) if item else fail(404, "RESOURCE_NOT_FOUND")
        if parts[0] == "artifacts":
            data = self.artifacts[parts[1]]
            wanted = request.headers.get("range")
            if wanted:
                start, end = (int(x) for x in wanted.removeprefix("bytes=").split("-"))
                return httpx.Response(206, content=data[start:end + 1], headers={
                    "content-type": "application/pdf", "content-range": f"bytes {start}-{end}/{len(data)}",
                    "accept-ranges": "bytes"})
            return httpx.Response(200, content=data, headers={"content-type": "application/pdf"})
        return fail(404, "RESOURCE_NOT_FOUND")

    def _created(self, kb_id: str, name: str, data: bytes, folder: str | None = None) -> httpx.Response:
        self.docs["d3"] = {"id": "d3", "name": name, "kb_id": kb_id, "state": "active", "active_version_id": None,
                           "active_build_id": None, "desired_build_id": "b3", "folder_id": folder, "revision": 1,
                           "processing": {"id": "j3", "state": "received", "build_id": "b3", "fence": 0,
                                          "error_code": None, "recovery": {"can_retry": False}}}
        self.artifacts["a3"] = data
        return ok({"document_id": "d3", "version_id": "v3", "build_id": "b3", "artifact_id": "a3",
                   "processing_state": "received"}, 202)

    def sent(self, method: str, path: str) -> list[tuple[str, str, dict, dict]]:
        return [c for c in self.calls if c[0] == method and c[1] == path]


@pytest.fixture
def fake():
    return FakeOjw()


@pytest.fixture
def token_path(tmp_path, fake):
    path = tmp_path / "token"
    path.write_text(fake.token + "\n", encoding="utf-8")
    return path


@pytest.fixture(name="client")
def adapter_client(fake, token_path, monkeypatch, tmp_path):
    monkeypatch.setenv("OJW_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("OJW_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("OJW_ADAPTER_KEY", fake.adapter_key)
    # the tests run the retry round themselves
    monkeypatch.setenv("OJW_REQUEUE_INTERVAL_S", "3600")
    client_mod.get_settings.cache_clear()
    ojw = Ojw(httpx.AsyncClient(base_url="https://ojw.example.com", transport=httpx.MockTransport(fake)),
              TokenFile(str(token_path)))
    with TestClient(create_app(ojw), headers={"Authorization": f"Bearer {fake.adapter_key}"}) as c:
        yield c
    client_mod.get_settings.cache_clear()


def test_key_is_required(client):
    wrong = secrets.token_hex(8)
    assert client.get("/v1/capabilities", headers={"Authorization": f"Bearer {wrong}"}).status_code == 401


def test_capabilities_take_file_types_from_ojw(client):
    caps = client.get("/v1/capabilities").json()
    assert caps["provider"]["type"] == "ojw-knora"
    assert caps["file_types"] == ["pdf", "md", "txt", "docx"]
    assert {"evidence", "uploads", "content.structure", "grep", "documents.file.range"} <= set(caps["features"])
    assert caps["limits"]["max_upload_mb"] == 500


def test_lists_document_knowledge_bases_in_use_with_stats(client):
    items = client.get("/v1/kbs").json()["items"]
    assert [k["id"] for k in items] == ["ojw_kb1"]
    assert items[0]["stats"] == {"documents": 2, "completed": 1, "processing": 1, "queued": 1, "failed": 0,
                                 "cancelled": 0}
    assert items[0]["config"] == {"chunk_size": SIZE, "chunk_overlap": OVERLAP}
    assert client.get("/v1/kbs/ojw_kbgone").status_code == 404


def test_document_views_map_status_and_folder(client):
    page = client.get("/v1/kbs/ojw_kb1/documents").json()
    by_id = {d["id"]: d for d in page["items"]}
    assert page["total"] == 2
    assert by_id["ojw_d1"]["parse_status"] == "completed"
    assert by_id["ojw_d1"]["folder_path"] == "设备/泵"
    assert by_id["ojw_d1"]["file_type"] == "pdf"
    assert by_id["ojw_d2"]["parse_status"] == "pending"
    only = client.get("/v1/kbs/ojw_kb1/documents", params={"status": "pending"}).json()
    assert [d["id"] for d in only["items"]] == ["ojw_d2"]
    counted = client.get("/v1/documents/ojw_d1", params={"counts": "true"}).json()
    assert counted["l1_chars"] == len(TEXT)
    assert counted["chunk_count"] == len(mapping.windows(len(TEXT), SIZE, OVERLAP))
    assert counted["created_at"].startswith("2026-01-01")


def test_page_reads_reuse_metadata_and_writes_refresh_the_list(client, fake):
    for path in ("/v1/kbs", "/v1/kbs/ojw_kb1", "/v1/kbs/ojw_kb1/documents", "/v1/kbs/ojw_kb1/folders"):
        assert client.get(path).status_code == 200
    assert len(fake.sent("GET", "/v1/kbs/kb1/documents")) == 1
    assert len(fake.sent("GET", "/v1/kbs/kb1/folders")) == 1
    created = client.post("/v1/kbs/ojw_kb1/documents/text", json={"title": "合成记录", "text": "合成正文"})
    assert created.status_code == 201
    assert client.get("/v1/kbs/ojw_kb1/documents").json()["total"] == 3
    assert client.get("/v1/kbs/ojw_kb1/folders").json()["stats"]["documents"] == 3
    assert client.delete("/v1/documents/ojw_d3").status_code == 204
    assert client.get("/v1/kbs/ojw_kb1/documents").json()["total"] == 2


def test_root_only_library_does_not_read_native_folders(client, fake):
    for doc in fake.docs.values():
        doc["folder_id"] = None
    assert client.get("/v1/kbs").json()["items"][0]["stats"]["documents"] == 2
    assert client.get("/v1/kbs/ojw_kb1/folders").json()["items"] == []
    assert client.get("/v1/kbs/ojw_kb1/documents").json()["total"] == 2
    assert not fake.sent("GET", "/v1/kbs/kb1/folders")
    assert len(fake.sent("GET", "/v1/kbs/kb1/documents")) == 1


def test_delete_folder_rechecks_membership_after_an_external_move(client, fake):
    assert client.get("/v1/kbs/ojw_kb1/documents").status_code == 200
    fake.docs["d1"]["folder_id"] = None
    response = client.delete("/v1/kbs/ojw_kb1/folders", params={"path": "设备"})
    assert response.status_code == 404
    assert not fake.sent("DELETE", "/v1/documents/d1")


def test_chunks_follow_ojw_windows_and_pages(client):
    page = client.get("/v1/documents/ojw_d1/chunks", params={"offset": 0, "limit": 2}).json()
    spans = mapping.windows(len(TEXT), SIZE, OVERLAP)
    assert page["total"] == len(spans)
    first, second = page["items"]
    assert first["content"] == TEXT[0:20] and first["id"] == "ojw_d1.0"
    assert first["source_locators"][0] == {"page": 1}
    assert second["content"] == TEXT[16:36]
    assert second["source_locators"] == [{"page": 2, "bbox": [72.0, 140.5, 520.0, 188.0]}]
    assert second["line_start"] == TEXT.count("\n", 0, 16) + 1


def test_content_levels(client):
    assert client.get("/v1/documents/ojw_d1/content").text == TEXT
    assert client.get("/v1/documents/ojw_d1/content", params={"level": "L0"}).text == ""
    assert client.get("/v1/documents/ojw_d1/content", params={"level": "L2"}).status_code == 501
    # a document still waiting for its first build has no text yet
    assert client.get("/v1/documents/ojw_d2/content").text == ""


def test_search_hits_carry_seq_line_pages_and_an_anchor(client, fake):
    result = client.post("/v1/search", json={"query": "出口压力", "kb_ids": ["ojw_kb1"], "top_k": 5}).json()
    hit = result["items"][0]
    assert hit["doc_id"] == "ojw_d1" and hit["kb_id"] == "ojw_kb1"
    assert hit["seq"] == 1 and hit["chunk_id"] == "ojw_d1.1"
    assert hit["line_start"] == TEXT.count("\n", 0, 20) + 1
    assert hit["anchor_id"] == "ojw_d1:ev:e1"
    assert hit["locators"] == [{"page": 2, "bbox": [72.0, 140.5, 520.0, 188.0]}]
    assert hit["version_id"] == "v1"
    sent = fake.sent("POST", "/v1/search")[0][2]
    assert sent == {"query": "出口压力", "kb_ids": ["kb1"], "mode": "hybrid", "top_k": 5}


def test_search_without_scope_covers_every_knowledge_base_in_batches(client, fake):
    for n in range(40):
        fake.kbs[f"k{n}"] = kb(f"k{n}", f"库{n}")
    client.post("/v1/search", json={"query": "泵", "options": {"mode": "sparse"}})
    batches = [c[2] for c in fake.sent("POST", "/v1/search")]
    assert [len(b["kb_ids"]) for b in batches] == [30, 11]
    assert {b["mode"] for b in batches} == {"sparse"}
    assert "kbfaq" not in batches[0]["kb_ids"] + batches[1]["kb_ids"]


def test_evidence_names_version_page_and_context(client):
    found = client.get("/v1/evidence/ojw_d1:ev:e1").json()
    assert found["doc_id"] == "ojw_d1" and found["version_id"] == "v1" and found["historical"] is False
    assert found["context_before"] == TEXT[:20] and found["context_after"] == TEXT[30:]
    assert found["locators"][0] == {"page": 2, "bbox": [72.0, 140.5, 520.0, 188.0]}
    assert found["locators"][-1]["line_start"] == TEXT.count("\n", 0, 20) + 1
    # an anchor naming another document, or not of this adapter's shape, is not found
    assert client.get("/v1/evidence/ojw_d2:ev:e1").status_code == 404
    assert client.get("/v1/evidence/ojw_d1:chunk:3").status_code == 404


def test_chunked_upload_goes_through_ojw_upload_session(client, fake):
    data = PDF * 3
    begun = client.post("/v1/uploads", json={"kb_id": "ojw_kb1", "file_name": "新规范.pdf", "file_size": len(data)})
    assert begun.status_code == 201
    upload_id = begun.json()["upload_id"]
    assert client.put(f"/v1/uploads/{upload_id}/parts/0", content=data).status_code == 200
    doc = client.post(f"/v1/uploads/{upload_id}/complete")
    assert doc.status_code == 201
    assert doc.json()["id"] == "ojw_d3" and doc.json()["parse_status"] == "pending"
    assert doc.json()["file_size"] == len(data)
    session = fake.sent("POST", "/v1/kbs/kb1/uploads")[0]
    assert session[2] == {"name": "新规范.pdf", "size": len(data)} and session[3].get("idempotency-key")
    assert fake.sent("PUT", "/v1/uploads/u1/content")
    assert fake.sent("POST", "/v1/uploads/u1/complete")[0][3].get("idempotency-key")
    # the original is served from the artifact the upload returned, ranges passed through
    fake.docs["d3"].update(active_version_id="v3", active_build_id="b3", processing={"state": "succeeded"})
    part = client.get("/v1/documents/ojw_d3/file", headers={"Range": "bytes=0-3"})
    assert part.status_code == 206 and part.content == data[:4]
    assert part.headers["content-range"] == f"bytes 0-3/{len(data)}"
    assert "filename*=UTF-8''" in part.headers["content-disposition"]


def test_original_found_through_a_chunk_evidence_when_not_recorded(client, fake):
    assert client.get("/v1/documents/ojw_d1/file").content == PDF
    search = fake.sent("POST", "/v1/search")[0][2]
    assert search["document_ids"] == ["d1"] and search["kb_ids"] == ["kb1"]


def test_unsupported_file_type_is_refused(client):
    files = {"file": ("图纸.dwg", b"x", "application/octet-stream")}
    refused = client.post("/v1/kbs/ojw_kb1/documents", files=files)
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "unsupported_file_type"


def test_text_ingest_is_named_markdown(client, fake):
    doc = client.post("/v1/kbs/ojw_kb1/documents/text", json={"title": "巡检记录", "text": "# 巡检\n正常"}).json()
    assert doc["title"] == "巡检记录.md"
    sent = fake.sent("POST", "/v1/kbs/kb1/documents")[0]
    assert sent[2]["source"] == {"kind": "text", "name": "巡检记录.md", "text": "# 巡检\n正常"}
    assert sent[3].get("idempotency-key")


def test_knowledge_base_write(client, fake):
    created = client.post("/v1/kbs", json={"name": "新库", "description": "说明", "config": {"chunk_size": 400}})
    assert created.status_code == 201 and created.json()["description"] == "说明"
    assert fake.sent("POST", "/v1/kbs")[0][2] == {"workspace_id": "ws1", "name": "新库"}
    patched = fake.sent("PATCH", "/v1/kbs/kb9")[0]
    assert patched[2] == {"description": "说明", "chunk_size": 400} and patched[3]["if-match"] == '"1"'
    assert client.delete("/v1/kbs/ojw_kb1").status_code == 204
    deletion = fake.sent("POST", "/v1/kbs/kb1/deletion")[0]
    assert deletion[2] == {"confirmation": "泵站库"} and deletion[3]["if-match"] == '"3"'
    assert client.get("/v1/kbs/ojw_kb1").status_code == 404


def test_document_delete_and_reprocess(client, fake):
    assert client.post("/v1/documents/ojw_d1/reprocess").status_code == 200
    assert fake.sent("POST", "/v1/documents/d1/rebuild")[0][2] == {"recipe": "text-v1"}
    assert client.delete("/v1/documents/ojw_d1").status_code == 204
    assert client.get("/v1/documents/ojw_d1").status_code == 404


def test_rotated_token_is_read_again_after_a_refusal(client, fake, token_path):
    assert client.get("/v1/kbs").status_code == 200
    # OJW rotated the token; the file keeps its size and time stamp, so only the refusal shows it
    stamp = token_path.stat()
    fake.token = secrets.token_hex(8)
    token_path.write_text(fake.token + "\n", encoding="utf-8")
    os.utime(token_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert client.get("/v1/kbs").status_code == 200
    fake.token = secrets.token_hex(8)
    refused = client.get("/v1/kbs")
    assert refused.status_code == 502 and refused.json()["error"]["code"] == "backend_auth"


def test_windows_follow_ojw_local_engine():
    assert mapping.windows(0, 800, 80) == []
    assert mapping.windows(50, 20, 4) == [(0, 20), (16, 36), (32, 50)]
    assert mapping.windows(20, 20, 4) == [(0, 20)]
    spans = mapping.windows(50, 20, 4)
    assert [mapping.seq_of(s, spans) for s in (0, 15, 16, 31, 32, 49)] == [0, 0, 1, 1, 2, 2]


def test_folder_paths_tolerate_cycles():
    paths = mapping.folder_paths([{"id": "a", "name": "甲", "parent_id": "b"}, {"id": "b", "name": "乙", "parent_id": "a"}])
    assert set(paths) == {"a", "b"}


def test_folders_are_listed_filtered_and_deleted(client, fake):
    caps = client.get("/v1/capabilities").json()
    assert {"folders", "folders.delete"} <= set(caps["features"])
    listed = client.get("/v1/kbs/ojw_kb1/folders").json()
    assert [(f["path"], f["documents"], f["completed"]) for f in listed["items"]] == [("设备", 1, 1), ("设备/泵", 1, 1)]
    assert listed["stats"]["documents"] == 2
    below = client.get("/v1/kbs/ojw_kb1/documents", params={"folder": "设备"}).json()
    assert [d["id"] for d in below["items"]] == ["ojw_d1"]
    assert client.get("/v1/kbs/ojw_kb1/documents", params={"folder": "设备", "recursive": "false"}).json()["total"] == 0
    root = client.get("/v1/kbs/ojw_kb1/documents", params={"recursive": "false"}).json()
    assert [d["id"] for d in root["items"]] == ["ojw_d2"]
    assert client.delete("/v1/kbs/ojw_kb1/folders", params={"path": "设备/"}).status_code == 204
    assert set(fake.docs) == {"d2"}
    assert client.delete("/v1/kbs/ojw_kb1/folders", params={"path": "设备"}).status_code == 404
    assert client.delete("/v1/kbs/ojw_kb1/folders", params={"path": ""}).status_code == 400


def test_upload_creates_the_missing_folders_before_acceptance(client, fake):
    files = {"file": ("规程.pdf", PDF, "application/pdf")}
    doc = client.post("/v1/kbs/ojw_kb1/documents", files=files, data={"folder_path": "设备/泵/新建/子目录"})
    assert doc.status_code == 201, doc.text
    assert doc.json()["folder_path"] == "设备/泵/新建/子目录"
    created = [c[2] for c in fake.sent("POST", "/v1/kbs/kb1/folders")]
    assert created == [{"name": "新建", "parent_id": "f2"}, {"name": "子目录", "parent_id": "f3"}]
    assert not fake.sent("POST", "/v1/kbs/kb1/document-batches")
    assert fake.docs["d3"]["revision"] == 1 and fake.docs["d3"]["folder_id"] == "f4"
    folders = client.get("/v1/kbs/ojw_kb1/folders").json()["items"]
    by_path = {item["path"]: item for item in folders}
    first = by_path["设备/泵/新建/子目录"]["first_uploaded_at"]
    assert first and by_path["设备/泵/新建"]["first_uploaded_at"] == first
    again = client.post("/v1/kbs/ojw_kb1/documents", files=files, data={"folder_path": "设备/泵/新建/子目录"})
    assert again.json()["folder_path"] == "设备/泵/新建/子目录"
    assert len(fake.sent("POST", "/v1/kbs/kb1/folders")) == 2


def test_chunked_upload_keeps_its_folder(client):
    data = b"%PDF-1.4 chunked"
    begun = client.post("/v1/uploads", json={"kb_id": "ojw_kb1", "file_name": "分片.pdf", "file_size": len(data),
                                             "folder_path": "资料"}).json()
    client.put(f"/v1/uploads/{begun['upload_id']}/parts/0", content=data)
    assert client.post(f"/v1/uploads/{begun['upload_id']}/complete").json()["folder_path"] == "资料"


def test_upload_resumes_and_replays_completion_without_a_second_document(client, fake):
    info = {"kb_id": "ojw_kb1", "file_name": "sample.pdf", "file_size": len(PDF),
            "process_overrides": {"resume_id": "a" * 32}}
    first = client.post("/v1/uploads", json=info).json()
    upload_id = first["upload_id"]
    part_url = f"/v1/uploads/{upload_id}/parts/0"
    assert client.put(part_url, content=PDF[:-1]).status_code == 400
    assert client.put(part_url, content=PDF).is_success
    resumed = client.post("/v1/uploads", json=info).json()
    assert resumed["upload_id"] == upload_id and resumed["received"]["0"]
    other = client.post("/v1/uploads", json=info | {"folder_path": "other"}).json()
    assert other["upload_id"] != upload_id and not other["received"]
    complete_url = f"/v1/uploads/{upload_id}/complete"
    document_id = client.post(complete_url).json()["id"]
    assert client.post(complete_url).json()["id"] == document_id
    assert len(fake.sent("POST", "/v1/uploads/u1/complete")) == 1
    assert client.post("/v1/uploads", json=info).json()["accepted"]
    limit = 500 * 1024**2
    assert client.post("/v1/uploads", json=info | {"file_size": limit, "process_overrides": {}}).status_code == 201
    assert client.post("/v1/uploads", json=info | {"file_size": limit + 1, "process_overrides": {}}).status_code == 413


def test_bad_folder_paths_are_refused(client):
    files = {"file": ("规程.pdf", PDF, "application/pdf")}
    assert client.post("/v1/kbs/ojw_kb1/documents", files=files, data={"folder_path": "a/../b"}).status_code == 400


def test_text_ingest_goes_into_its_folder(client, fake):
    doc = client.post("/v1/kbs/ojw_kb1/documents/text", json={"title": "记录", "text": "正文", "folder_path": "设备"})
    assert doc.json()["folder_path"] == "设备"
    assert fake.sent("POST", "/v1/kbs/kb1/documents")[0][2]["folder_id"] == "f1"
    assert not fake.sent("POST", "/v1/kbs/kb1/document-batches")


def test_search_hits_name_their_folder(client):
    hit = client.post("/v1/search", json={"query": "出口压力", "kb_ids": ["ojw_kb1"]}).json()["items"][0]
    assert hit["folder_path"] == "设备/泵"


def test_a_build_made_stale_by_the_folder_move_is_retried(client, fake):
    files = {"file": ("规程.pdf", PDF, "application/pdf")}
    doc = client.post("/v1/kbs/ojw_kb1/documents", files=files, data={"folder_path": "资料"}).json()
    fake.docs["d3"]["revision"] = 2
    app_module.requeue().add("d3", "b3")
    fake.docs["d3"]["processing"] |= {"state": "failed", "error_code": "SOURCE_POLICY_CHANGED",
                                      "recovery": {"can_retry": True}}
    assert client.get(f"/v1/documents/{doc['id']}").json()["parse_status"] == "pending"
    client.portal.call(app_module.retry_moved)
    retry = fake.sent("POST", "/v1/jobs/j3/retry")[0]
    assert retry[2] == {"document_revision": 2} and retry[3]["if-match"] == '"0"'
    assert fake.docs["d3"]["processing"]["state"] == "queued"
    # settled: a later failure is reported, not retried again
    fake.docs["d3"]["processing"] |= {"state": "failed", "error_code": "SOURCE_POLICY_CHANGED"}
    client.portal.call(app_module.retry_moved)
    assert len(fake.sent("POST", "/v1/jobs/j3/retry")) == 1
    assert client.get(f"/v1/documents/{doc['id']}").json()["parse_status"] == "failed"


def test_a_moved_document_whose_build_succeeded_is_forgotten(client, fake):
    files = {"file": ("规程.pdf", PDF, "application/pdf")}
    client.post("/v1/kbs/ojw_kb1/documents", files=files, data={"folder_path": "资料"})
    fake.docs["d3"]["processing"]["state"] = "succeeded"
    client.portal.call(app_module.retry_moved)
    fake.docs["d3"]["processing"] |= {"state": "failed", "error_code": "SOURCE_POLICY_CHANGED"}
    client.portal.call(app_module.retry_moved)
    assert not fake.sent("POST", "/v1/jobs/j3/retry")


def test_reprocess_of_a_never_published_document_retries_its_build(client, fake):
    client.post("/v1/kbs/ojw_kb1/documents/text", json={"title": "记录", "text": "正文"})
    fake.docs["d3"]["processing"] |= {"state": "failed", "error_code": "PROCESSING_FAILED",
                                      "recovery": {"can_retry": True}}
    assert client.post("/v1/documents/ojw_d3/reprocess").json()["parse_status"] == "pending"
    assert fake.sent("POST", "/v1/jobs/j3/retry") and not fake.sent("POST", "/v1/documents/d3/rebuild")
    fake.docs["d3"]["processing"] |= {"state": "failed", "error_code": "OCR_REQUIRED", "recovery": {"can_retry": False}}
    assert client.post("/v1/documents/ojw_d3/reprocess").status_code == 409


def test_only_point_boxes_on_a_page_are_placed():
    assert mapping.placeable({"page": 1, "bbox": [0, 0, 10, 10]})
    assert not mapping.placeable({"page": 1, "bbox": [0, 0, 10, 10], "unit": "px"})
    assert not mapping.placeable({"page": "1", "bbox": [0, 0, 10, 10]})
    assert not mapping.placeable({"page": 1, "bbox": [0, 0, 10]})
    found = mapping.locators({"pages": [1], "regions": [{"page": 1, "bbox": [1, 2, 3, 4], "unit": "px"}]})
    assert found == [{"page": 1}]


def test_evidence_context_needs_a_span_inside_the_text():
    assert mapping.span_in("abcdef", 1, 3) and mapping.span_in("abcdef", 6, 6)
    assert not mapping.span_in(None, 1, 3)
    assert not mapping.span_in("abcdef", 4, 2)
    assert not mapping.span_in("abcdef", 1, 7)
    assert not mapping.span_in("abcdef", "1", 3)
