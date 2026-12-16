"""Offline Chromium regression. Run python3 tests/desktop_spaces.py dist after npm run build."""

import sys
from pathlib import Path
from unittest import TestCase
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def check_space_switch(dist):
    check = TestCase()
    spaces = [
        {"space_id": "main", "backend_id": "dap", "name": "默认空间"},
        {"space_id": "empty", "backend_id": "dap", "name": "编辑室"},
        {"space_id": "second", "backend_id": "dap", "name": "资料室"},
    ]
    library = {"space_id": "main", "backend_id": "dap", "kb_id": "dap_demo", "owner": "owner", "name": "内部研讨"}
    groups = [
        {"group_id": "board", "name": "资料编审组", "user_ids": ["member-a"], "group_ids": ["team"]},
        {"group_id": "team", "name": "值班小组", "user_ids": ["member-a", "member-b", "former"], "group_ids": []},
    ]
    grant = {"source": "owner", "kb_id": "dap_demo", "subject_type": "group", "subject_id": "board",
             "role_id": "viewer", "role_name": "阅览者", "version": 1, "actor_id": "owner", "actions": ["read"]}
    independent = dict(grant, source="admin", actor_id="admin")
    assignments = [grant]
    libraries = [library, dict(library, space_id="second", kb_id="dap_b", name="第二个库", owner="member-b")]
    scope = "platform"
    lookups = []
    revocations = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/api/enterprise/overview":
            tenant = route.request.post_data_json.get("tenant_id")
            return route.fulfill(json={
                "tenant_id": tenant, "tenants": [{"tenant_id": "north"}], "scope": scope,
                "spaces": spaces if tenant else [], "kbs": libraries if tenant else [],
                "users": [{"user_id": "member-a"}, {"user_id": "member-b"}] if tenant else [],
                "groups": groups if tenant else [], "assignments": assignments if tenant else [],
            })
        if path == "/api/enterprise/lookup":
            lookups.append(route.request.post_data_json)
            return route.fulfill(json={"owner": False, "actions": ["read"], "creatable_spaces": [],
                                      "sources": [dict(grant, paths=[["资料编审组", "值班小组", "member-b"]])]})
        if path == "/api/enterprise/revoke-share":
            revocations.append(route.request.post_data_json)
            assignments.remove(grant)
            return route.fulfill(status=204)
        asset = (dist / path.lstrip("/")).resolve()
        if asset.is_relative_to(dist) and asset.is_file():
            return route.fulfill(path=asset)
        return route.abort()

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        page.add_init_script("localStorage.setItem('openjiuwen_access_token', 'offline-test')")
        page.goto("http://localhost/enterprise.html")
        picker = page.locator(".space-picker")
        selected = page.locator(".scope .ant-select").last
        dialog = page.get_by_role("dialog")
        rows = page.locator("tr.ant-table-row")

        def choose(control, text):
            control.click()
            page.locator(".ant-select-item-option:visible").filter(has_text=text).click()

        expect(picker).to_contain_text("全部知识空间")
        expect(selected).to_contain_text("全部知识库")
        expect(rows).to_have_count(3)
        expect(page.get_by_text("分配权限")).to_have_count(0)
        find = page.get_by_placeholder("搜索成员、知识库或空间")
        find.fill("member-b")
        expect(rows).to_have_count(2)
        target = rows.filter(has_text="内部研讨")
        expect(target).to_contain_text("资料编审组")
        target.get_by_role("button", name="详情").click()
        expect(dialog).to_contain_text("资料编审组 → 值班小组 → member-b")
        check.assertEqual(lookups, [dict(tenant_id="north", kb_id="dap_demo", user_id="member-b")])
        dialog.get_by_text("关闭", exact=True).click()
        expect(dialog).to_have_count(0)
        target.get_by_role("button", name="内部研讨").click()
        expect(picker).to_contain_text("默认空间")
        expect(selected).to_contain_text("内部研讨")
        group = page.get_by_role("button", name="资料编审组")
        expect(group).to_contain_text("查看成员（2）")
        group.click()
        expect(dialog.get_by_text("member-a", exact=True)).to_have_count(1)
        expect(dialog).not_to_contain_text("former")
        expect(dialog).to_contain_text("直接加入")
        search = dialog.get_by_placeholder("搜索姓名或账号")
        search.fill("MEMBER-B")
        expect(dialog).not_to_contain_text("member-a")
        expect(dialog).to_contain_text("member-b")
        expect(dialog).to_contain_text("值班小组")
        search.fill("no-match")
        expect(dialog).to_contain_text("未找到匹配的成员")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(selected).to_contain_text("内部研讨")
        assignments.append(independent)
        page.reload()
        expect(rows).to_have_count(3)
        expect(rows.filter(has_text="member-a")).to_contain_text("管理员分配")
        expect(rows.filter(has_text="member-a")).to_contain_text("所有者共享")
        choose(selected, "内部研讨")
        revoke = page.get_by_role("button", name="收回共享")
        revoke.click()
        expect(dialog).to_contain_text("owner 共享的「阅览者」v1")
        expect(dialog).to_contain_text("其他来源仍授予阅读与检索")
        expect(dialog).to_contain_text("该组及其子组")
        dialog.get_by_role("button", name="取消").click()
        expect(dialog).to_have_count(0)
        check.assertEqual(revocations, [])
        revoke.click()
        dialog.get_by_role("button", name="确认收回").click()
        expect(dialog).to_have_count(0)
        expect(revoke).to_have_count(0)
        expect(page.get_by_role("row").filter(has_text="资料编审组")).to_contain_text("管理员分配")
        expect(group).to_have_count(1)
        expected = dict(tenant_id="north", kb_id="dap_demo", subject_type="group", subject_id="board",
                        role_id="viewer", version=1, shared_by="owner", actions=["read"])
        check.assertEqual(revocations, [expected])
        for name in ("编辑室", "默认空间"):
            choose(picker, name)
            check.assertEqual(errors, [])
            expect(picker).to_contain_text(name)
            if name == "编辑室":
                expect(selected).to_have_text("暂无知识库")
                expect(selected.locator("input")).to_be_disabled()
                expect(page.get_by_text("这个空间还没有知识库")).to_be_visible()
                expect(page.get_by_text("分配权限")).to_have_count(0)
                expect(page.get_by_text("访问名单")).to_have_count(0)
            else:
                expect(selected).to_contain_text("全部知识库")
                expect(rows).to_have_count(2)
                choose(selected, "内部研讨")
                expect(selected).to_contain_text("内部研讨")
                expect(page.get_by_text("分配权限")).to_be_visible()
                expect(page.get_by_text("访问名单")).to_be_visible()
        choose(selected, "全部知识库")
        expect(rows).to_have_count(2)
        choose(picker, "全部知识空间")
        expect(rows).to_have_count(3)
        scope = "space"
        page.reload()
        expect(picker).to_contain_text("默认空间")
        expect(rows).to_have_count(2)
        choose(picker, "资料室")
        expect(rows).to_have_count(3)
        expect(page.locator(".ant-select-item-option:visible").filter(has_text="全部知识空间")).to_have_count(0)
        page.locator(".ant-select-item-option:visible").filter(has_text="默认空间").click()
        expect(rows).to_have_count(1)
        page.locator(".ant-select-item-option:visible").filter(has_text="资料室").click()
        expect(picker).to_contain_text("资料室")
        expect(rows).to_have_count(1)
        spaces[:] = spaces[-1:]
        libraries[:] = libraries[-1:]
        page.reload()
        expect(picker.locator("input")).to_be_disabled()
        expect(picker).to_contain_text("资料室")
        expect(rows).to_have_count(1)
        page.locator("nav button").filter(has_text="共享策略").click()
        expect(page.locator(".heading")).to_contain_text("知识空间")
        expect(page.locator(".policy-panels")).not_to_contain_text("north")
        expect(page.locator(".policy-panels").get_by_text("设置", exact=True)).to_have_count(1)
        page.get_by_text("查看知识库授权", exact=True).click()
        expect(picker).to_contain_text("资料室")
        expect(selected).to_contain_text("全部知识库")
        expect(rows).to_have_count(1)
        check.assertEqual(errors, [])
        browser.close()


if __name__ == "__main__":
    check_space_switch(Path(sys.argv[1]).resolve())
