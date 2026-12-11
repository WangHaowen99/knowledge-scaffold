"""Folders of a knowledge base (contract 9.8): the folder list, folder filters on the document list, folder delete."""

from __future__ import annotations

from datetime import datetime, timezone

from kb_service import folders


def group(folder: str, status: str, kind: str, n: int, chunks: int = 0) -> dict:
    return {"folder": folder, "parse_status": status, "kind": kind, "n": n, "chunks": chunks}


def test_paths_are_normalised():
    assert folders.norm("/规程\\一次网/") == "规程/一次网"
    assert folders.norm(None) == "" and folders.norm("///") == ""
    assert folders.valid("规程/一次网") and not folders.valid("") and not folders.valid("a/../b")


def test_folders_use_earliest_live_document_across_children(api_client, fake_pool):
    early = datetime(2020, 1, 1, tzinfo=timezone.utc)
    later = early.replace(day=2)

    def handler(kind, sql, args):
        if "GROUP BY" in sql:
            assert "min(created_at) AS first_uploaded_at" in sql and "deleted_at IS NULL" in sql
            return [dict(group("alpha", "pending", "md", 3), first_uploaded_at=later),
                    dict(group("alpha/child", "completed", "md", 1), first_uploaded_at=early),
                    dict(group("beta", "completed", "md", 2), first_uploaded_at=later)]
        return None

    fake_pool(handler)
    result = api_client.get("/v1/kbs/kb_demo/folders").json()
    assert {item["path"]: item["first_uploaded_at"] for item in result["items"]} == {
        "alpha": early.isoformat(), "alpha/child": early.isoformat(), "beta": later.isoformat(),
    }


def test_folders_count_everything_below_them_by_status_and_type():
    items = folders.summarize([
        group("", "completed", "pdf", 5, 50),
        group("规程/一次网", "completed", "pdf", 3, 30),
        group("规程/一次网", "pending", "docx", 1),
        group("规程/二次网", "failed", "pdf", 1),
        group("规程/二次网", "processing", "xlsx", 2),
        group("手册", "cancelled", "url", 1),
    ])
    by_path = {i["path"]: i for i in items}
    assert [i["path"] for i in items] == ["手册", "规程", "规程/一次网", "规程/二次网"]
    top = by_path["规程"]
    # a folder without documents of its own still appears, counted with its subfolders
    assert top["documents"] == 7 and top["chunks"] == 30
    assert (top["completed"], top["processing"], top["queued"], top["failed"], top["cancelled"]) == (3, 3, 1, 1, 0)
    assert top["file_types"] == {"pdf": 4, "docx": 1, "xlsx": 2}
    assert by_path["规程/一次网"]["queued"] == 1 and by_path["规程/一次网"]["processing"] == 1
    assert by_path["手册"]["cancelled"] == 1


def _list_handler(seen: list):
    def handler(kind, sql, args):
        if "FROM documents" in sql:
            seen.append(args)
            return [] if kind == "fetch" else 0
        return None

    return handler


def test_document_list_filters_by_folder_and_level(api_client, fake_pool):
    seen: list = []
    fake_pool(_list_handler(seen))
    assert api_client.get("/v1/kbs/kb_demo/documents", params={"folder": "/规程/"}).status_code == 200
    assert (
        api_client.get("/v1/kbs/kb_demo/documents", params={"folder": "规程", "recursive": "false"}).status_code == 200
    )
    assert api_client.get("/v1/kbs/kb_demo/documents", params={"recursive": "false"}).status_code == 200
    assert api_client.get("/v1/kbs/kb_demo/documents").status_code == 200
    # (folder, recursive) of each list query: subtree, this folder only, top level only, no filter
    assert [a[3:5] for a in seen[::2]] == [("规程", True), ("规程", False), ("", False), (None, True)]


def test_folder_list_and_delete(api_client, fake_pool, monkeypatch):
    from kb_service import documents

    deleted: list[str] = []

    async def delete(tenant_id, doc_ids):
        deleted.extend(doc_ids)

    def handler(kind, sql, args):
        if "GROUP BY" in sql:
            return [group("规程/一次网", "completed", "pdf", 2, 8)]
        if sql.startswith("SELECT id FROM documents"):
            return [{"id": "doc_a"}, {"id": "doc_b"}] if args[1] == "规程" else []
        return None

    monkeypatch.setattr(documents, "delete_many", delete)
    fake_pool(handler)
    items = api_client.get("/v1/kbs/kb_demo/folders").json()["items"]
    assert [(i["path"], i["documents"], i["chunks"]) for i in items] == [("规程", 2, 8), ("规程/一次网", 2, 8)]
    assert api_client.delete("/v1/kbs/kb_demo/folders", params={"path": "/规程/"}).status_code == 204
    assert deleted == ["doc_a", "doc_b"]
    assert api_client.delete("/v1/kbs/kb_demo/folders", params={"path": "其他"}).status_code == 404
    assert api_client.delete("/v1/kbs/kb_demo/folders", params={"path": "a/../b"}).status_code == 400


def test_search_hits_carry_the_documents_folder(fake_pool):
    import asyncio

    from kb_service import retrieval

    def handler(kind, sql, args):
        if "FROM documents" in sql:
            return [
                {
                    "id": "doc_a",
                    "title": "巡检要点",
                    "file_name": "巡检要点.md",
                    "file_type": "md",
                    "folder_path": "/规程\\一次网/",
                    "l1_key": None,
                }
            ]
        return None

    fake_pool(handler)
    hit = retrieval.Hit(
        chunk_id="c1",
        document_id="doc_a",
        kb_id="kb_demo",
        seq=0,
        chunk_type="text",
        content="正文",
        context_header="",
        start_offset=0,
        end_offset=2,
        line_start=1,
        anchor_id=None,
        source_locators=[],
    )
    (attached,) = asyncio.run(retrieval._attach_documents([hit]))
    assert attached.as_snake()["folder_path"] == "规程/一次网" and attached.as_dict()["folderPath"] == "规程/一次网"


def test_chunks_name_the_wiki_pages_that_cite_them(api_client, fake_pool, monkeypatch):
    from kb_service import retrieval

    async def get_document(tenant_id, doc_id, kb_ids=None):
        return {"id": doc_id, "kb_id": "kb_demo"}

    def handler(kind, sql, args):
        if sql.startswith("SELECT count(*) FROM chunks"):
            return 2
        if "FROM chunks WHERE document_id" in sql:
            return [{"id": "c1", "seq": 0}, {"id": "c2", "seq": 1}]
        if "FROM wiki_pages" in sql:
            return [
                {
                    "slug": "concept/loss-rate",
                    "title": "失水率",
                    "page_type": "concept",
                    "chunk_refs": {"doc_a": ["c1"], "doc_b": ["c2"]},
                },
                {
                    "slug": "entity/pump",
                    "title": "补水泵",
                    "page_type": "entity",
                    "chunk_refs": {"doc_a": ["c1", "c2"]},
                },
            ]
        return []

    monkeypatch.setattr(retrieval, "get_document", get_document)
    fake_pool(handler)
    items = api_client.get("/v1/documents/doc_a/chunks").json()["items"]
    by_id = {c["id"]: [p["slug"] for p in c["wiki_pages"]] for c in items}
    # sorted by title; a page's references to another document do not count
    assert by_id == {"c1": ["concept/loss-rate", "entity/pump"], "c2": ["entity/pump"]}


def test_snapshot_stats_include_root_and_do_not_double_count_nested_folders():
    from kb_service import folders
    rows = [
        {"folder": "alpha/child", "parse_status": "completed", "kind": "md", "n": 2, "chunks": 6},
        {"folder": "beta", "parse_status": "pending", "kind": "md", "n": 3, "chunks": 0},
        {"folder": "", "parse_status": "failed", "kind": "pdf", "n": 1, "chunks": 0},
    ]
    assert folders.document_stats(rows) == {"documents": 6, "completed": 2, "processing": 3, "queued": 3,
                                           "failed": 1, "cancelled": 0, "chunks": 6}
    roots = [folder for folder in folders.summarize(rows) if "/" not in folder["path"]]
    assert sum(folder["documents"] for folder in roots) + 1 == 6
