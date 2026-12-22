"""Studio 表单、草稿原文及高级原文保存必须核对数据表；全部资料为人工合成。"""

from tests.studio_client import draft_request
import json

import pytest

from app.services import studio_form
from tests.proc import git
from tests.test_i1_studio_form import api, entry, put_form  # noqa: F401

NOTE_ROW = "| 审核备注 | review_note | 合成备注 | 否 | 字符串 | 无 | 无 |\n"


@pytest.mark.parametrize("mode", ["schema", "free", None])
@pytest.mark.parametrize("editor", ["form", "draft", "raw"])
def test_missing_table_attribute_save_preserves_revision_and_draft(api, mode, editor):
    client, pid, root = api
    path = root / "ontology/object/门店.md"
    baseline = path.read_text(encoding="utf-8").replace("# 数据来源\n", "# 数据来源\ndemo_item\n")
    baseline = baseline.replace("\n\n# 关联对象", "\n" + NOTE_ROW + "\n# 关联对象")
    path.write_text(baseline, encoding="utf-8")
    meta_path = root / ".onto-web.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if mode is None:
        meta.pop("schema_mode", None)
    else:
        meta["schema_mode"] = mode
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    table = root / "resource/excel/demo_item.csv"
    table.parent.mkdir(parents=True, exist_ok=True)
    table.write_text("store_id,store_name,review_note\nD001,Alpha,synthetic\n", encoding="utf-8")
    (root / "resource/materials.json").write_text(
        json.dumps({"resource/excel/demo_item.csv": {"purpose": "schema"}}), encoding="utf-8"
    )
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "test: synthetic table binding")
    before = path.read_bytes()
    head = git(root, "rev-parse", "HEAD")
    current = entry(client, pid, "object:门店")
    assert any(field["column"] == "review_note" for field in current["fields"])
    content = baseline.replace(NOTE_ROW, "")
    url = f"/api/v1/projects/{pid}/studio/entries/object:门店"
    if editor == "form":
        form = studio_form.form_from_entry(current)
        form["fields"] = [field for field in form["fields"] if field["column"] != "review_note"]
        saved = put_form(client, pid, current["id"], form, current["revision"])
    else:
        saved = draft_request(client, "PUT", f"{url}/draft", json={"content": content, "base_revision": current["revision"]})
    assert saved.status_code == 200, saved.text
    if editor == "raw":
        response = client.put(f"/api/v1/projects/{pid}/files/content", json={
            "path": current["path"], "content": content, "base_revision": current["revision"],
            "expected_draft_update_tag": saved.json()["draft"]["draft_update_tag"],
        })
    else:
        response = draft_request(client, "POST", f"{url}/submit", json={})

    if mode == "schema":
        body = response.json()
        if editor == "raw":
            assert response.status_code == 422 and body["code"] == "check_rejected", body
            errors = body["details"]["errors"]
        else:
            assert response.status_code == 200 and body["result"] == "rejected", body
            errors = body["errors"]
        assert any("review_note" in error["message"] and "没有对应的属性" in error["message"] for error in errors)
        assert path.read_bytes() == before
        assert git(root, "rev-parse", "HEAD") == head
        draft = client.get(f"{url}/draft").json()["draft"]
        assert draft is not None and "review_note" not in draft["content"]
        # 补齐后可继续保存；其他对象的未绑定状态不影响当前对象。
        corrected = baseline.replace("合成备注", "合成补充备注")
        fixed = draft_request(client, "PUT", f"{url}/draft", json={"content": corrected, "base_revision": current["revision"]})
        assert fixed.status_code == 200, fixed.text
        result = draft_request(client, "POST", f"{url}/submit", json={})
        assert result.json()["result"] == "committed", result.text
        assert path.read_text(encoding="utf-8") == corrected
        assert git(root, "rev-parse", "HEAD") != head
        assert entry(client, pid, current["id"])["draft"] is None
    else:
        assert response.status_code == 200, response.text
        if editor != "raw":
            assert response.json()["result"] == "committed", response.text
        assert path.read_text(encoding="utf-8") == content
