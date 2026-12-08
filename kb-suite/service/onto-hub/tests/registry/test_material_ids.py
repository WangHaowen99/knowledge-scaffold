"""Knowledge-base ids for materials recorded by name only, and one source per document (ontology-package/v1 §6).

The demo package's ``materials.json`` names its documents without ids; the fake kb-gateway lists them the way
kb-service does (title without the extension, ``file_name`` and ``file_type`` with it).
"""

import json
import posixpath

import pytest

from onto_hub.registry import materials as mats

KB_NAME = "换热站运维知识库"
SEED_P12 = "resource/others/一次网运行调度规程（2025 修订）.pdf"
# the name modeling-adapter stores that file under (whitespace becomes "_")
ENGINE_P12 = "resource/others/一次网运行调度规程（2025_修订）.pdf"
P12_FOLDER = "运行规程/一次网"


def kb_doc(doc_id: str, file_name: str, folder: str, kb_id: str = "kb-ops") -> dict:
    stem, ext = posixpath.splitext(file_name)
    return {"id": doc_id, "kb_id": kb_id, "title": stem, "file_name": file_name, "file_type": ext.lstrip("."),
            "folder_path": folder}


@pytest.fixture
def seeded_docs(demo_dir) -> dict[str, dict]:
    """A knowledge-base document for every knowledge-base material of the demo package, by material path."""
    found = json.loads((demo_dir / "materials.json").read_text(encoding="utf-8"))
    return {path: kb_doc(f"doc-{i}", source["title"], source["folder"])
            for i, (path, source) in enumerate(found.items()) if source["kind"] == "kb"}


def rows(hub, package_id: str) -> dict[str, dict]:
    return hub.registry._material_rows(package_id)


def lineage(hub, package_id: str, version: str = "1.1.0") -> dict:
    response = hub.client.get(f"/v1/packages/{package_id}/versions/{version}/lineage", headers=hub.headers())
    assert response.status_code == 200, response.text
    return response.json()


def kb_groups(body: dict) -> list[dict]:
    return [g for g in body["sources"] if g["kind"] == "kb"]


# ---------- names ----------

def test_names_compare_loosely_but_keep_the_extension():
    assert mats.file_key("一次网运行调度规程（2025 修订）.pdf") == mats.file_key("一次网运行调度规程(2025_修订).PDF")
    assert mats.file_key("调度指令，管理办法.docx") == mats.file_key("调度指令_管理办法.docx")
    assert mats.file_key("规程.pdf") != mats.file_key("规程.docx")
    # a title without its extension takes the stored file's, so it cannot stand for another kind of file
    assert mats.material_names(ENGINE_P12, {"title": "一次网运行调度规程（2025 修订）"}) == [
        "一次网运行调度规程（2025_修订）.pdf", "一次网运行调度规程（2025 修订）.pdf"]
    assert mats.document_names({"title": "规程", "file_type": "docx"}) == ["规程.docx"]


def test_pick_document_by_name_and_folder():
    docs = [kb_doc("d-a", "失水补水管理规定.docx", "运行规程/一次网"),
            kb_doc("d-b", "失水补水管理规定.docx", "运行规程/二次网"),
            kb_doc("d-c", "规程 A.pdf", "x"), kb_doc("d-d", "规程_A.pdf", "x"), kb_doc("d-e", "规程A.docx", "x")]
    names = ["失水补水管理规定.docx"]
    assert mats.pick_document(docs, names, "运行规程/二次网")["id"] == "d-b"
    assert mats.pick_document(docs, names, "/运行规程/一次网/")["id"] == "d-a"
    # same name in two folders and no folder recorded: cannot tell, no id
    assert mats.pick_document(docs, names, None) is None
    assert mats.pick_document(docs, names, "设备手册") is None
    # the same name wins over a name that is only loosely the same; two loose ones are ambiguous
    assert mats.pick_document(docs, ["规程 A.pdf"], "x")["id"] == "d-c"
    assert mats.pick_document(docs, ["规程　a.PDF"], "x") is None
    assert mats.pick_document(docs, ["规程A.xlsx"], "x") is None


# ---------- filled from kb-gateway ----------

def test_ids_are_filled_from_kb_gateway_and_written_back(hub, demo_package, seeded_docs):
    hub.kbgw.kbs = [{"id": "kb-ops", "name": KB_NAME}, {"id": "kb-other", "name": "其他知识库"}]
    hub.kbgw.docs = {"kb-ops": list(seeded_docs.values())}
    body = lineage(hub, demo_package)
    (kb,) = kb_groups(body)
    assert kb["id"] == "kb:kb-ops" and kb["kb_id"] == "kb-ops" and kb["name"] == KB_NAME and kb["documents"] == 18
    stored = rows(hub, demo_package)
    assert all(stored[path]["doc_id"] == doc["id"] and stored[path]["kb_id"] == "kb-ops"
               for path, doc in seeded_docs.items())
    assert "doc_id" not in stored["resource/excel/换热站台账.xlsx"]
    # written back: later reads do not look anything up again
    asked = hub.kbgw.calls.count("/v1/kbs")
    item = hub.run(hub.registry.source_item, demo_package, f"file:{SEED_P12}#p:12")
    assert item["doc"]["kb_id"] == "kb-ops" and item["doc"]["doc_id"] == seeded_docs[SEED_P12]["id"]
    assert item["doc"]["page"] == 12 and item["resolvable"] is True
    assert hub.kbgw.calls.count("/v1/kbs") == asked
    overview = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.0/overview", headers=hub.headers()).json()
    assert overview["sources"][0] == {"kind": "kb", "kb_id": "kb-ops", "name": KB_NAME, "documents": 18}


def test_loose_titles_and_same_names_in_other_folders(hub, demo_package, seeded_docs):
    p12 = seeded_docs[SEED_P12]
    loose_p12 = kb_doc("doc-loose", "一次网运行调度规程(2025_修订).pdf", P12_FOLDER)
    decoys = [kb_doc("doc-word", "一次网运行调度规程（2025 修订）.docx", P12_FOLDER),
              kb_doc("doc-other-folder", "失水补水管理规定.docx", "运行规程/二次网")]
    hub.kbgw.kbs = [{"id": "kb-ops", "name": KB_NAME}]
    hub.kbgw.docs = {"kb-ops": [loose_p12, *decoys, *(d for d in seeded_docs.values() if d is not p12)]}
    lineage(hub, demo_package)
    stored = rows(hub, demo_package)
    assert stored[SEED_P12]["doc_id"] == "doc-loose"
    water = "resource/others/失水补水管理规定.docx"
    assert stored[water]["doc_id"] == seeded_docs[water]["id"]


def test_nothing_found_stays_null_without_errors(hub, demo_package, seeded_docs):
    hub.kbgw.up = False
    body = lineage(hub, demo_package)
    assert kb_groups(body)[0]["kb_id"] is None
    assert all("doc_id" not in s for s in rows(hub, demo_package).values())
    # kb-gateway is not asked again right away ...
    asked = hub.kbgw.calls.count("/v1/kbs")
    lineage(hub, demo_package)
    assert hub.kbgw.calls.count("/v1/kbs") == asked
    # ... unless a new material is recorded; now the knowledge base is there but one document is not
    hub.kbgw.up = True
    hub.kbgw.kbs = [{"id": "kb-ops", "name": KB_NAME}]
    hub.kbgw.docs = {"kb-ops": [d for path, d in seeded_docs.items() if path != SEED_P12]}
    hub.run(hub.registry.remember_material, demo_package, path="resource/others/新增资料.pdf",
            source={"kind": "kb", "kb_name": "已删除的知识库", "title": "新增资料.pdf"})
    item = hub.run(hub.registry.source_item, demo_package, f"file:{SEED_P12}#p:3")
    assert item["doc"]["kb_id"] == "kb-ops" and item["doc"]["doc_id"] is None and item["resolvable"] is True
    stored = rows(hub, demo_package)
    assert stored[SEED_P12]["kb_id"] == "kb-ops" and "doc_id" not in stored[SEED_P12]
    assert "kb_id" not in stored["resource/others/新增资料.pdf"]
    groups = {g["id"]: g for g in kb_groups(lineage(hub, demo_package))}
    assert groups["kb:kb-ops"]["documents"] == 18 and groups["kb:已删除的知识库"]["kb_id"] is None


# ---------- one source per document ----------

def test_engine_name_and_seeded_name_are_one_source(hub, demo_package):
    """Modeling registers the file under the engine's name with ids: the seeded record gets them, lineage shows it
    once, and anchors with either name resolve to it. kb-gateway lists nothing here, so the other seeded documents
    keep no ids and stay in a group of their own."""
    modeling = {"kind": "kb", "kb_id": "kb-ops", "doc_id": "doc-p12", "kb_name": KB_NAME, "folder": P12_FOLDER,
                "title": "一次网运行调度规程（2025 修订）"}
    hub.run(hub.registry.remember_material, demo_package, path=ENGINE_P12, source=modeling)
    stored = rows(hub, demo_package)
    assert stored[SEED_P12]["doc_id"] == "doc-p12" and stored[SEED_P12]["kb_id"] == "kb-ops"
    for path in (SEED_P12, ENGINE_P12, "resource/一次网运行调度规程（2025 修订）.pdf"):
        doc = hub.run(hub.registry.resolve_anchor, demo_package, f"file:{path}#p:12")
        assert (doc["kb_id"], doc["doc_id"]) == ("kb-ops", "doc-p12"), path
    resolver = hub.run(hub.registry.resolver, demo_package)
    assert resolver.item_id(ENGINE_P12) == resolver.item_id(SEED_P12) == f"doc:{SEED_P12}"
    body = lineage(hub, demo_package)
    groups = kb_groups(body)
    assert [g["kb_id"] for g in groups] == ["kb-ops", None]
    ops = groups[0]
    assert [i["id"] for i in ops["items"]] == [f"doc:{SEED_P12}"] and ops["items"][0]["kind"] == "pdf"
    assert ops["name"] == KB_NAME and groups[1]["documents"] == 17


def test_seeded_name_registered_after_the_engine_name_borrows_the_ids(hub):
    package_id = hub.client.post("/v1/packages", headers=hub.headers(), json={"name": "p"}).json()["id"]
    remember = hub.registry.remember_material
    hub.run(remember, package_id, path=ENGINE_P12,
            source={"kind": "kb", "kb_id": "kb-ops", "doc_id": "doc-p12", "kb_name": KB_NAME, "folder": P12_FOLDER})
    # the same name in another folder or another knowledge base is another document
    hub.run(remember, package_id, path="resource/a/一次网运行调度规程（2025 修订）.pdf",
            source={"kind": "kb", "kb_name": KB_NAME, "folder": "运行规程/二次网"})
    hub.run(remember, package_id, path="resource/b/一次网运行调度规程（2025 修订）.pdf",
            source={"kind": "kb", "kb_id": "kb-dev", "kb_name": KB_NAME, "folder": P12_FOLDER})
    hub.run(remember, package_id, path=SEED_P12,
            source={"kind": "kb", "kb_name": KB_NAME, "folder": P12_FOLDER, "title": "一次网运行调度规程（2025 修订）.pdf"})
    stored = rows(hub, package_id)
    assert stored[SEED_P12]["doc_id"] == "doc-p12"
    assert "doc_id" not in stored["resource/a/一次网运行调度规程（2025 修订）.pdf"]
    assert "doc_id" not in stored["resource/b/一次网运行调度规程（2025 修订）.pdf"]
    resolver = hub.run(hub.registry.resolver, package_id)
    assert resolver.documents() == [ENGINE_P12, "resource/a/一次网运行调度规程（2025 修订）.pdf",
                                    "resource/b/一次网运行调度规程（2025 修订）.pdf"]


def test_a_registration_with_ids_wins_over_a_lookup(hub, demo_package):
    """Ids looked up are only added to records that still lack them."""
    registry = hub.registry
    hub.run(registry.remember_material, demo_package, path=SEED_P12,
            source={"kind": "kb", "kb_id": "kb-ops", "doc_id": "doc-p12", "kb_name": KB_NAME})
    registry._write_ids(demo_package, {SEED_P12: {"kb_id": "kb-ops", "doc_id": "doc-x"}})
    assert rows(hub, demo_package)[SEED_P12]["doc_id"] == "doc-p12"
