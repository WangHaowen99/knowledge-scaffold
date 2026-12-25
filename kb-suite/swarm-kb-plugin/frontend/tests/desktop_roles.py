"""Offline desktop smoke test using a built plugin and synthetic enterprise RPC responses.

Run python3 -B tests/desktop_roles.py /path/to/dist with Playwright and Chromium installed.
"""

import logging
import sys
from pathlib import Path
from unittest import TestCase
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

logger = logging.Logger("desktop_roles", logging.INFO)
check = TestCase()
DIST = Path(sys.argv[1]).resolve()
ACTIONS = ["read", "download", "upload", "update", "delete", "config"]
FEATURES = ["kbs.write", "folders", "folders.delete", "ingest.file", "uploads", "ingest.text",
            "documents.file", "documents.file.range", "documents.reprocess", "documents.delete"]
BACKEND = {"id": "dap", "label": "DA", "type": "deepanalyze"}
KB = {"id": "dap_demo", "backend": BACKEND, "name": "合成资料库", "description": "", "config": {},
      "features": FEATURES, "stats": {"documents": 1, "completed": 1, "processing": 0, "failed": 0}}
DOC = {"id": "dap_file", "kb_id": KB["id"], "title": "合成资料", "file_name": "sample.txt", "file_type": "txt",
       "file_size": 4, "parse_status": "completed", "source_type": "file", "summary": "示例",
       "created_at": "2026-01-01T00:00:00Z", "folder_path": "", "chunk_count": 1}


def role(key, actions, version=1):
    return {"role_id": key, "name": "资料协作", "version": version,
            "enabled": True, "scope": "tenant", "actions": actions, "description": ""}


def local_bundle(route):
    path = urlsplit(route.request.url)
    file = DIST / path.path.lstrip("/")
    if path.hostname == "example.org" and file.is_file() and file.resolve().is_relative_to(DIST):
        route.fulfill(path=file)
    else:
        route.abort()


class Desktop:
    def __init__(self, page):
        self.page = page
        self.calls = []
        self.errors = []
        self.kb = dict(KB)
        self.doc = dict(DOC)
        self.files = None
        self.roles = [role("view", ["read"], 2), role("add", ["upload"]),
                      role("download", ["read", "download"]), role("other", ["read"])]
        self.policy = {"enabled": True, "subjects": ["user", "group", "all"],
                       "actions": ["read", "upload"], "role_ids": ["view", "download", "add"]}
        self.shares = []
        self.conflict = False
        self.source = {}
        self.replace_during_read = False
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.route("**/*", local_bundle)
        page.expose_function("mockCall", self.call)
        page.add_init_script("""
          window.savedParts = [];
          window.showSaveFilePicker = async () => ({ createWritable: async () => ({
            write: async bytes => window.savedParts.push(bytes.length),
            close: async () => { window.saved = true; }
          }) });
          window.workswarmEnterpriseKnowledgeRpc = async (method, params) => {
            if (method === 'docs.file_range' && params.doc_id === 'ojw_large') {
              const { offset, length } = params;
              return Response.json({result: {offset, total: 21 * 1024 * 1024, data: btoa('x'.repeat(length))}});
            }
            const frame = await window.mockCall(method, params);
            return Response.json(frame, {status: frame.error ? 409 : 200});
          }
        """)
        page.set_default_timeout(4000)

    def call(self, method, params):
        self.calls.append((method, params))
        if self.files is not None:
            if method == "docs.list":
                matches = [doc for doc in self.files if (params.get("q") or "") in doc["title"]]
                offset = params.get("offset", 0)
                return {"result": {"items": matches[offset:offset + params["limit"]], "total": len(matches)}}
            if method == "docs.get":
                return {"result": next(doc for doc in self.files if doc["id"] == params["doc_id"])}
            if method == "docs.delete":
                self.files = [doc for doc in self.files if doc["id"] != params["doc_id"]]
        if method == "evidence.get":
            return {"result": self.source}
        if method == "docs.content":
            if self.replace_during_read:
                self.doc["build_id"] = "b3"
            return {"result": "# 合成文档\n\n本月新增70件\n\n库存5700件"}
        if method == "shares.change":
            if self.conflict:
                self.conflict = False
                return {"error": "角色版本已变化，请重新选择"}
            subject = (params["subject_type"], params["subject_id"])
            self.shares = [s for s in self.shares if (s["subject_type"], s["subject_id"]) != subject]
            if not params["remove"]:
                selection = next(r for r in self.roles if r["role_id"] == params["role_id"])
                self.shares.append({**params, "source": "owner", "role_name": selection["name"],
                                    "actor_id": "operator_a", "actions": selection["actions"]})
            return {"result": {"recorded": True}}
        if method == "kbs.update":
            check.assertEqual(set(params), {"kb_id", "name", "description"})
            self.kb.update(name=params["name"], description=params["description"])
        responses = {
            "backends.list": {"items": [{**BACKEND, "features": FEATURES, "healthy": True,
                                         "file_types": ["txt"], "limits": {}, "readonly": False,
                                         "spaces": [{"space_id": "dap_space", "name": "示例空间"}]}]},
            "kbs.list": {"items": [self.kb]}, "kbs.get": self.kb, "kbs.update": self.kb, "kbs.create": self.kb,
            "docs.list": {"items": [self.doc], "total": 1}, "docs.get": self.doc, "folders.list": {"items": []},
            "docs.chunks": {"items": [], "total": 0},
            "docs.file_range": {"data": "ZGVtbw==", "offset": 0, "total": 4, "content_type": "text/plain"},
            "mineru.get": {"saved": None, "checks": {}, "backends": []},
            "mineru.status": {"backends": []},
            "docs.reprocess": {}, "docs.delete": None,
            "upload.begin": {"upload_id": "dap_upload", "part_count": 1, "part_size": 4},
            "upload.part": {}, "upload.complete": {"id": "dap_new"},
            "shares.list": {"users": [{"user_id": "operator_a"}, {"user_id": "operator_b"}],
                            "groups": [{"group_id": "review", "name": "示例组"}],
                            "roles": self.roles, "policy": self.policy, "assignments": self.shares},
        }
        if method not in responses:
            self.errors.append(method)
            return {"error": "unexpected call"}
        return {"result": responses.get(method)}

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def open(self, actions, *, owner=False, link="", backend=None):
        if backend is None:
            backend = BACKEND.copy()
        # Changing just the hash would keep the previous account's page mounted.
        self.page.goto("about:blank")
        self.calls.clear()
        self.kb = {**KB, "id": self.doc.get("kb_id"), "backend": backend,
                   "access": {"role": "owner" if owner else "viewer", "actions": actions,
                              "owner": "operator_a" if owner else None}}
        if actions is None:
            del self.kb["access"]["actions"]
        elif "read" not in actions:
            self.kb["stats"] = {}
        self.page.goto(f"https://example.org/index.html{link}")
        self.page.locator(".main-title").wait_for()
        if not owner or backend["id"] != "dap" or actions is None:
            expect(self.button("共享")).to_have_count(0)

    def narrow_navigation(self):
        self.open(ACTIONS, owner=True)
        toggle = self.button("切换知识库")
        toggle.click()
        self.page.locator(".tree-kb-name").first.click()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(self.page.locator(".main-title")).to_be_visible()

        toggle.click()
        self.button("解析组件设置").click()
        dialog = self.page.get_by_role("dialog")
        expect(dialog.get_by_role("tab", name="解析偏好")).to_be_visible()
        dialog.get_by_role("button", name="关闭", exact=True).click()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(self.page.locator(".main-title")).to_be_visible()
        logger.info("PASS narrow enterprise navigation and personal parser settings")

    def sharing(self):
        self.open(ACTIONS, owner=True)
        self.button("共享").click()
        self.button("新增共享").click()
        dialog = self.page.get_by_role("dialog")
        expect(dialog.get_by_role("combobox").locator("option")).to_have_count(2)
        expect(dialog.get_by_text("超出共享上限的操作为下载原件")).to_be_visible()
        expect(dialog.get_by_text("此角色不在允许共享的名单中")).to_be_visible()
        expect(dialog.get_by_role("radio", disabled=True)).to_have_count(2)
        dialog.get_by_role("combobox").select_option("operator_b")
        dialog.get_by_role("radio").first.check()
        self.button("确认共享").click()
        expect(dialog.get_by_text("operator_b")).to_be_visible()
        check.assertEqual(self.shares[0]["version"], 2)
        self.button("更换角色").click()
        dialog.get_by_role("radio").nth(1).check()
        self.button("保存更改").click()
        expect(dialog.get_by_role("table")).to_contain_text("上传资料")
        self.button("撤销").click()
        self.button("确认撤销").click()
        expect(dialog.get_by_text("暂无共享记录")).to_be_visible()
        self.button("新增共享").click()
        self.button("授权组").click()
        dialog.get_by_role("combobox").select_option("review")
        dialog.get_by_role("radio").first.check()
        self.button("确认共享").click()
        expect(dialog.get_by_role("table")).to_contain_text("示例组")
        self.button("新增共享").click()
        self.button("组织全员").click()
        dialog.get_by_role("radio").first.check()
        expect(self.button("确认共享")).to_be_disabled()
        dialog.get_by_role("checkbox").check()
        self.button("确认共享").click()
        expect(dialog.get_by_role("table")).to_contain_text("组织全员")
        sent = [data for method, data in self.calls if method == "shares.change"]
        actual = [(s["subject_type"], s["subject_id"], s["role_id"], s["version"], s["remove"]) for s in sent]
        check.assertEqual(actual, [
            ("user", "operator_b", "view", 2, False), ("user", "operator_b", "add", 1, False),
            ("user", "operator_b", "add", 1, True), ("group", "review", "view", 2, False),
            ("all", "all", "view", 2, False)])
        self.button("新增共享").click()
        self.conflict = True
        self.policy["enabled"] = False
        dialog.get_by_role("combobox").select_option("operator_b")
        dialog.get_by_role("radio").first.check()
        self.button("确认共享").click()
        expect(dialog.get_by_role("alert")).to_contain_text("版本已变化")
        expect(self.button("新增共享")).to_be_disabled()
        dialog.locator(".modal-foot").get_by_text("关闭").click()
        self.page.get_by_role("tab", name="设置").click()
        expect(self.button("删除知识库")).to_be_visible()
        self.button("新建知识库").click()
        expect(dialog.get_by_text("示例空间")).to_be_visible()
        dialog.locator("input").first.fill("合成库")
        dialog.get_by_role("button", name="创建", exact=True).click()
        expect(dialog).to_have_count(0)
        expected = {"backend": "dap", "space_id": "dap_space", "name": "合成库", "description": ""}
        check.assertIn(("kbs.create", expected), self.calls)
        logger.info("PASS owner shares, role limits, conflict refresh, explicit creation space")

    def snapshots(self):
        self.open(ACTIONS, owner=True)
        self.policy.update(enabled=True, actions=ACTIONS, role_ids=None)
        self.shares[0].update(version=1)
        self.shares[1].update(role_id="download", version=1, actions=["read"])
        self.button("共享").click()
        table = self.page.get_by_role("table", name="我的共享")
        expect(table).to_contain_text("历史版本")
        expect(table).to_contain_text("部分权限已收回")
        expect(table).not_to_contain_text("下载原件")
        table.get_by_role("row").filter(has_text="组织全员").get_by_text("更换角色").click()
        expect(self.button("保存更改")).to_be_disabled()
        self.page.get_by_role("radio").nth(2).check()
        self.button("保存更改").click()
        expect(table).to_contain_text("下载原件")
        self.open(None, owner=True)
        self.page.get_by_role("tab", name="设置").click()
        expect(self.button("删除知识库")).to_be_visible()
        logger.info("PASS retained role version, explicit regrant after policy relaxation and legacy gateway")

    def limited_access(self):
        self.open(["upload"], link="#/kbs/dap_demo/docs/dap_file")
        expect(self.page.get_by_role("tab", name="上传资料")).to_be_visible()
        expect(self.page.get_by_role("tab", name="设置")).to_have_count(0)
        expect(self.page.locator(".search-input")).to_have_count(0)
        with self.page.expect_file_chooser() as chooser:
            self.button("选择文件").click()
        chooser.value.set_files({"name": "new.txt", "mimeType": "text/plain", "buffer": b"demo"})
        expect(self.page.locator(".upload-tray")).to_contain_text("已上传")
        uploads = [name for name, _ in self.calls if name.startswith("upload.")]
        check.assertEqual(uploads, ["upload.begin", "upload.part", "upload.complete"])
        forbidden = ("docs.", "folders.", "search", "jobs.")
        check.assertEqual([name for name, _ in self.calls if name.startswith(forbidden)], [])
        logger.info("PASS upload-only page, file transfer and old document link")

        self.open(["config"])
        expect(self.button("删除知识库")).to_have_count(0)
        expect(self.button("上传")).to_have_count(0)
        expect(self.page.get_by_role("tab", name="文件")).to_have_count(0)
        self.page.locator(".settings-body input").first.fill("示例新名称")
        self.button("保存").click()
        expect(self.page.locator(".main-title")).to_contain_text("示例新名称")
        check.assertEqual({name for name, _ in self.calls}, {"backends.list", "kbs.list", "kbs.get", "kbs.update"})
        logger.info("PASS config-only rename, no delete or document requests")

    def check_pager_below(self, selector):
        pager = self.page.get_by_role("navigation", name="文件分页")
        expect(pager).to_be_in_viewport(ratio=1)
        viewport = self.page.locator(selector).bounding_box()
        check.assertLessEqual(viewport["y"] + viewport["height"], pager.bounding_box()["y"] + 1)
        check.assertTrue(pager.evaluate("element => element.scrollWidth <= element.clientWidth"))

    def pagination(self):
        self.files = [{**DOC, "id": f"dap_doc_{index}", "title": f"{'匹配' if index < 201 else '其他'}-{index}",
                       "can_download": False} for index in range(500)]
        self.open(["read", "delete"])
        pager = self.page.get_by_role("navigation", name="文件分页")
        titles = self.page.locator(".files-table .doc-title")
        seen = []
        for start, end in [(1, 200), (201, 400), (401, 500)]:
            if start == 201:
                self.button("第 2 页").click()
            elif start == 401:
                self.button("下一页").click()
            expect(pager).to_contain_text(f"{start}–{end} / 共 500 个")
            self.check_pager_below(".files")
            expect(titles.first).to_be_in_viewport()
            expect(pager.locator('button[aria-current="page"]')).to_have_text(str((start - 1) // 200 + 1))
            seen.extend(titles.all_text_contents())
            titles.last.scroll_into_view_if_needed()
            expect(titles.last).to_be_in_viewport(ratio=1)
            self.check_pager_below(".files")
        check.assertEqual(seen, [doc["title"] for doc in self.files])
        expect(self.button("下一页")).to_be_disabled()
        titles.last.click()
        expect(self.page.locator(".doc-card-head")).to_contain_text("其他-499")
        self.check_pager_below(".file-list-body")
        self.button("上一页").click()
        expect(self.page.locator(".file-item-name").first).to_have_text("匹配-200")
        self.page.locator(".doc-card-tools").get_by_title("关闭").click()
        expect(titles.first).to_have_text("匹配-200")
        self.page.get_by_placeholder("按标题筛选").fill("匹配")
        expect(pager).to_contain_text("1–200 / 共 201 个")
        self.button("下一页").click()
        expect(pager).to_contain_text("201–201 / 共 201 个")
        titles.first.hover()
        self.page.get_by_title("删除", exact=True).click()
        self.page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).click()
        expect(titles).to_have_count(200)
        expect(pager).to_have_count(0)
        self.button("清除筛选").click()
        expect(pager).to_contain_text("1–200 / 共 499 个")
        expect(self.button("上一页")).to_be_disabled()
        self.files = None
        logger.info("PASS document pagination, detail sidebar, filter reset and last-page deletion")

    def many_pages(self):
        self.files = [{**DOC, "id": f"dap_doc_{index}", "title": f"合成资料-{index}"} for index in range(2400)]
        self.open(["read"])
        pager = self.page.get_by_role("navigation", name="文件分页")
        expect(pager).to_contain_text("1–200 / 共 2400 个")
        self.check_pager_below(".files")
        if self.page.viewport_size["width"] < 640:
            expect(self.button("第 1 页")).to_have_count(0)
            self.button("下一页").click()
            expect(pager).to_contain_text("201–400 / 共 2400 个")
            expect(pager).to_contain_text("2 / 12")
        else:
            self.button("第 5 页").click()
            expect(pager).to_contain_text("801–1000 / 共 2400 个")
            expect(pager.get_by_text("…", exact=True)).to_have_count(2)
            self.button("第 12 页").click()
            expect(pager).to_contain_text("2201–2400 / 共 2400 个")
            expect(self.button("下一页")).to_be_disabled()
        self.check_pager_below(".files")
        self.files = None
        logger.info("PASS compact and numbered pagination at %s px", self.page.viewport_size["width"])

    def documents(self):
        self.doc.update(can_download=False)
        self.open(["read", "update"])
        self.page.locator(".doc-title").first.hover()
        expect(self.page.get_by_title("删除", exact=True)).to_have_count(0)
        self.page.get_by_title("重新解析", exact=True).click()
        expect(self.page.get_by_role("status")).to_contain_text("已重新排队")
        check.assertIn(("docs.reprocess", {"doc_id": DOC["id"]}), self.calls)
        self.open(["read", "delete"])
        self.page.locator(".doc-title").first.hover()
        expect(self.page.get_by_title("重新解析", exact=True)).to_have_count(0)
        self.page.get_by_title("删除", exact=True).click()
        self.page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).click()
        expect(self.page.get_by_role("status")).to_contain_text("已删除")
        check.assertIn(("docs.delete", {"doc_id": DOC["id"]}), self.calls)
        logger.info("PASS update and delete as separate document operations")

        self.doc.update(can_update=False, can_delete=False)
        self.open(["read", "download", "update", "delete"])
        self.page.locator(".doc-title").first.click()
        self.page.locator(".doc-card-tools").wait_for()
        for action in ("下载原文件", "删除", "重新解析"):
            expect(self.page.get_by_title(action, exact=True)).to_have_count(0)
        check.assertEqual([name for name, _ in self.calls if name.startswith("docs.file")], [])
        self.doc.update(can_download=True)
        self.open(["read"])
        self.page.locator(".doc-title").first.click()
        expect(self.page.get_by_title("下载原文件")).to_be_visible()
        expect(self.page.get_by_text("demo", exact=True)).to_be_visible()
        check.assertIn("docs.file_range", [name for name, _ in self.calls])
        self.kb["access"]["actions"] = ["upload"]
        self.kb["stats"] = {}
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(self.page.get_by_role("tab", name="上传资料")).to_be_visible()
        expect(self.page.locator(".doc-card-tools")).to_have_count(0)
        logger.info("PASS document exceptions and access refresh")

        ojw = {"id": "ojw", "type": "ojw-knora", "label": "OJW"}
        self.open(["read"], owner=True, backend=ojw)
        self.page.locator(".doc-title").first.wait_for()
        expect(self.button("上传")).to_have_count(0)
        expect(self.page.get_by_role("tab", name="设置")).to_have_count(0)
        expect(self.page.get_by_title("删除", exact=True)).to_have_count(0)
        self.page.locator(".doc-title").first.click()
        self.page.locator(".doc-card-tools").wait_for()
        expect(self.page.get_by_title("下载原文件")).to_have_count(0)
        self.doc.update(id="ojw_large", file_name="sample.bin", file_type="bin", file_size=21 * 1024 ** 2)
        self.open(None, backend=ojw)
        self.page.locator(".doc-title").first.click()
        self.page.get_by_title("下载原文件").click()
        self.page.wait_for_function("window.saved === true", timeout=12000)
        check.assertEqual(self.page.evaluate("window.savedParts"), [size * 1024 ** 2 for size in (8, 8, 5)])
        logger.info("PASS OJW read-only and segmented download on legacy gateway advertising original files")

    def citations(self):
        ojw = {"id": "ojw", "type": "ojw-knora", "label": "OJW"}
        link = "#/kbs/ojw_demo/docs/ojw_file?evidence=sample"
        self.doc = dict(DOC, id="ojw_file", kb_id="ojw_demo", version_id="v2", build_id="b2", can_download=False)
        current = {"anchor_id": "ojw_file:ev:sample", "kb_id": "ojw_demo", "doc_id": "ojw_file",
                   "version_id": "v2", "build_id": "b2", "historical": False, "text": "库存5700件",
                   "locators": [{"line_start": 5, "line_end": 5}]}

        def follow():
            self.open(["read"], link=link, backend=ojw)

        for change in ({"historical": True}, {"version_id": "v1"}, {"build_id": "b1"}, {"build_id": None}):
            self.source = {**current, **change, "text": "库存3200件", "locators": [{"line_start": 3}]}
            follow()
            expect(self.page.get_by_role("alert")).to_contain_text("版本已变化")
            check.assertFalse(any(name == "docs.content" for name, _ in self.calls))
        self.source = current
        follow()
        expect(self.page.locator(".md-hit")).to_have_text("库存5700件")
        self.replace_during_read = True
        follow()
        expect(self.page.get_by_role("alert")).to_contain_text("版本已变化")
        expect(self.page.locator(".md-hit")).to_have_count(0)
        logger.info("PASS current, historical and concurrently replaced OJW document builds")


if __name__ == "__main__":
    logger.addHandler(logging.StreamHandler(sys.stdout))
    with sync_playwright() as runtime, runtime.chromium.launch(headless=True) as browser:
        desktop = Desktop(browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block"))
        desktop.sharing()
        desktop.snapshots()
        desktop.limited_access()
        desktop.pagination()
        desktop.many_pages()
        desktop.documents()
        desktop.citations()
        check.assertEqual(desktop.errors, [])
        narrow = Desktop(browser.new_page(viewport={"width": 390, "height": 844}, service_workers="block"))
        narrow.narrow_navigation()
        narrow.many_pages()
        check.assertEqual(narrow.errors, [])
