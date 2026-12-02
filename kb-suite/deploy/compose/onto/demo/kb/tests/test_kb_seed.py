"""seed_kb.py against a fake kb-gateway (httpx.MockTransport).

Creates the knowledge base once, uploads each file once with its folder, counts duplicates as there, reports
failures, stays away under the trust layer.
"""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

import httpx
import pytest

import seed_kb

KB = "kb_000000000001"
_DISPOSITION = re.compile(r'name="([^"]+)"(?:; filename="([^"]*)")?')


def _form(request: httpx.Request) -> dict[str, str]:
    """The fields of a multipart body; the file field as its file name."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    fields = {}
    for part in request.content.split(b"--" + boundary):
        head, _, body = part.partition(b"\r\n\r\n")
        found = _DISPOSITION.search(head.decode("utf-8", "replace"))
        if found:
            fields[found[1]] = found[2] if found[2] is not None else body.rstrip(b"\r\n").decode("utf-8")
    return fields


class FakeGateway:
    """kb-gateway's /v1 management routes the seed uses; lists documents seven at a time."""

    def __init__(self, kbs: list[dict] | None = None, docs: list[dict] | None = None,
                 duplicates: set[str] | None = None, broken: set[str] | None = None) -> None:
        self.kbs = list(kbs or [])
        self.docs = list(docs or [])
        self.duplicates = duplicates or set()
        self.broken = broken or set()
        self.created: list[dict] = []
        self.uploads: list[dict[str, str]] = []
        self.listed_offsets: list[int] = []
        self.keys: set[str] = set()

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.keys.add(request.headers.get("authorization", ""))
        method, path = request.method, request.url.path
        if (method, path) == ("GET", "/v1/kbs"):
            return httpx.Response(200, json={"items": self.kbs, "unavailable_backends": []})
        if (method, path) == ("POST", "/v1/kbs"):
            body = json.loads(request.content)
            self.created.append(body)
            kb = {"id": KB, "name": body["name"], "description": body.get("description"), "backend": "weknora"}
            self.kbs.append(kb)
            return httpx.Response(201, json=kb)
        if (method, path) == ("GET", f"/v1/kbs/{KB}/documents"):
            offset = int(request.url.params["offset"])
            self.listed_offsets.append(offset)
            limit = min(7, int(request.url.params["limit"]))
            return httpx.Response(200, json={"items": self.docs[offset: offset + limit], "total": len(self.docs)})
        if (method, path) == ("POST", f"/v1/kbs/{KB}/documents"):
            return self._upload(_form(request))
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no route"}})

    def _upload(self, form: dict[str, str]) -> httpx.Response:
        name = form["file"]
        if name in self.broken:
            return httpx.Response(502, json={"error": {"code": "backend_unavailable", "message": "后端不可用"}})
        if name in self.duplicates:
            return httpx.Response(409, json={"error": {"code": "duplicate", "message": "已有相同内容的文档"}})
        self.uploads.append(form)
        doc = {"id": f"doc_{len(self.docs)}", "kb_id": KB, "file_name": name, "title": name,
               "folder_path": form.get("folder_path", ""), "parse_status": "pending"}
        self.docs.append(doc)
        return httpx.Response(201, json=doc)


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "files"
    for relative in ("运行规程/一次网/一次网运行调度规程（2025 修订）.pdf", "运行规程/一次网/失水补水管理规定.docx",
                     "运行规程/应急处置/管网泄漏处置流程.pdf", "设备手册/补水泵铭牌参数.xlsx",
                     "检修记录 2025/补水泵检修记录汇总.xlsx", "根目录说明.pdf"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(secrets.token_bytes(64))
    (root / "设备手册/.DS_Store").write_bytes(b"\0")
    return root


def _env(**extra: str) -> dict[str, str]:
    return {"KBGW_URL": "https://kbgw.example.org", "KBS_PLUGIN_KEY": secrets.token_hex(16), **extra}


def _run(fake: FakeGateway, root: Path, env: dict[str, str]) -> tuple[int, str]:
    out: list[str] = []
    code = seed_kb.main([str(root)], env, out.append, httpx.MockTransport(fake.handle))
    return code, "".join(out)


EXPECTED = {
    ("一次网运行调度规程（2025 修订）.pdf", "运行规程/一次网"), ("失水补水管理规定.docx", "运行规程/一次网"),
    ("管网泄漏处置流程.pdf", "运行规程/应急处置"), ("补水泵铭牌参数.xlsx", "设备手册"),
    ("补水泵检修记录汇总.xlsx", "检修记录 2025"), ("根目录说明.pdf", ""),
}


def test_first_run_creates_the_knowledge_base_and_uploads_every_file_with_its_folder(tree):
    fake, env = FakeGateway(), _env(KBS_DEMO_KB_BACKEND="kbs")
    code, out = _run(fake, tree, env)
    assert code == 0
    assert fake.created == [{"name": "换热站运维知识库", "description": seed_kb.KB_DESCRIPTION, "backend": "kbs"}]
    assert {(form["file"], form["folder_path"]) for form in fake.uploads} == EXPECTED
    assert fake.keys == {f"Bearer {env['KBS_PLUGIN_KEY']}"}
    assert env["KBS_PLUGIN_KEY"] not in out
    assert "6 uploaded, 0 already there, 0 failed" in out


def test_a_second_run_changes_nothing(tree):
    fake = FakeGateway()
    _run(fake, tree, _env())
    fake.created.clear()
    fake.uploads.clear()
    code, out = _run(fake, tree, _env())
    assert code == 0
    assert (fake.created, fake.uploads) == ([], [])
    assert "换热站运维知识库 exists" in out
    assert "0 uploaded, 6 already there" in out


def test_files_already_there_by_folder_and_name_or_by_content_are_skipped(tree):
    others = [{"id": f"doc_x{i}", "file_name": f"其他资料 {i}.pdf", "folder_path": "其他"} for i in range(12)]
    there = {"id": "doc_y", "file_name": "补水泵铭牌参数.xlsx", "folder_path": "/设备手册/"}
    same_name_elsewhere = {"id": "doc_z", "file_name": "管网泄漏处置流程.pdf", "folder_path": "运行规程"}
    fake = FakeGateway(kbs=[{"id": KB, "name": "换热站运维知识库"}], docs=[*others, there, same_name_elsewhere],
                       duplicates={"失水补水管理规定.docx"})
    code, out = _run(fake, tree, _env())
    assert code == 0
    assert fake.created == []
    # 14 documents, seven a page
    assert fake.listed_offsets == [0, 7]
    uploaded = {(form["file"], form["folder_path"]) for form in fake.uploads}
    assert uploaded == EXPECTED - {("补水泵铭牌参数.xlsx", "设备手册"), ("失水补水管理规定.docx", "运行规程/一次网")}
    assert "4 uploaded, 2 already there, 0 failed" in out


def test_a_failed_upload_is_reported_and_the_others_still_go_up(tree):
    fake = FakeGateway(broken={"管网泄漏处置流程.pdf"})
    code, out = _run(fake, tree, _env())
    assert code == 1
    assert "运行规程/应急处置/管网泄漏处置流程.pdf: HTTP 502 backend_unavailable" in out
    assert len(fake.uploads) == 5


def test_trust_layer_on_makes_no_call_and_lists_the_folders(tree):
    fake = FakeGateway()
    code, out = _run(fake, tree, _env(KBGW_TRUST_MODE="required"))
    assert code == 0
    assert fake.keys == set()
    for folder in ("运行规程/一次网", "运行规程/应急处置", "设备手册", "检修记录 2025"):
        assert f"  {folder}\n" in out


def test_no_files_is_a_failure(tmp_path):
    code, out = _run(FakeGateway(), tmp_path / "nothing", _env())
    assert code == 1
    assert "python build.py" in out


def test_the_default_tree_is_the_committed_files():
    names = {item.shown for item in seed_kb.local_files(seed_kb.HERE / "files")}
    assert "运行规程/一次网/一次网运行调度规程（2025 修订）.pdf" in names
    assert len(names) == 21
