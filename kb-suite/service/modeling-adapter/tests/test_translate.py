"""Pure translation rules: engine shapes -> contract shapes."""

from __future__ import annotations

from modeling_adapter import translate as tr


def test_clean_text_and_anchors():
    text = ("## 小结\n已写入 [[补水泵]] 和 [[补水装置|补水设备]]，"
            "见 `file:resource/others/规程.pdf#p:12`。\n```json\n[]\n```")
    assert tr.clean_text(text) == "小结\n已写入 补水泵 和 补水设备，见 file:resource/others/规程.pdf#p:12。"
    assert tr.anchors_in("见 resource/excel/台账.xlsx#sheet:泵!A1，以及 file:resource/others/规程.pdf#p:3。") == [
        "file:resource/excel/台账.xlsx#sheet:泵!A1", "file:resource/others/规程.pdf#p:3"]
    assert tr.plain_label("合并（推荐）") == ("合并", True)
    assert tr.plain_label("不合并（保守）") == ("不合并", False)
    assert len(tr.clean_text("字" * 3000)) == tr.TEXT_MAX


def test_engine_question_drops_the_custom_option():
    question = {"question_id": "perm-1", "title": "是同一个吗？", "background_md": "依据 [[规程]]",
                "anchors": [{"n": 1, "anchor": "file:resource/others/a.pdf#p:1"}],
                "options": [{"id": "0.0", "label": "是（推荐）", "recommended": True, "custom": False},
                            {"id": "0.1", "label": "否", "recommended": False, "custom": False},
                            {"id": "0.custom", "label": "其他，我来说", "custom": True}],
                "allow_custom": True, "multi": False}
    assert tr.engine_question(question) == {
        "title": "是同一个吗？", "background": "依据 规程", "anchors": ["file:resource/others/a.pdf#p:1"],
        "options": [{"id": "0.0", "label": "是", "recommended": True},
                    {"id": "0.1", "label": "否", "recommended": False}],
        "allow_custom": True, "multi": False}


def test_step_state_mapping():
    assert tr.step_state(None) == "pending"
    assert tr.step_state({"state": "confirmed", "flags": {}}) == "done"
    assert tr.step_state({"state": "confirmed", "flags": {"needs_review": True}}) == "pending"
    assert tr.step_state({"state": "pending_confirm"}) == "running"
    assert tr.step_state({"state": "stale"}) == "pending"
    assert tr.step_state({"state": "skipped"}) == "skipped"
    node = {"actions": [{"kind": "start", "target": "运行 x", "verify": True}, {"kind": "refresh", "target": "/a b "}]}
    assert tr.node_target(node) == "/a b"


def test_check_matches_the_demo_card():
    view = {"gates": [
        {"id": "data_binding", "title": "数据绑定", "status": "fail", "summary": "2 个对象和数据表对不上",
         "blocking": True, "degradable": True},
        {"id": "solver_contract", "status": "pass", "summary": "ok", "blocking": False},
        {"id": "package_structure", "status": "pass", "summary": "ok", "blocking": False},
        {"id": "diagram.gate", "title": "图示关卡", "status": "warn", "summary": "1 张图没确认", "blocking": False},
    ]}
    check = tr.check_event(view, (50, 55))
    assert check == {"passed": True, "items": [
        {"id": "structure", "label": "结构与引用检查", "status": "ok", "value": "通过", "blocking": False},
        {"id": "provenance", "label": "条目出处", "status": "ok", "value": "50 / 55", "blocking": False},
        {"id": "mapping", "label": "还没接数据源，属性对不上数据", "status": "warn", "value": "不挡发布",
         "blocking": False},
        {"id": "gate:diagram.gate", "label": "图示关卡", "status": "warn", "value": "1 张图没确认", "blocking": False},
    ]}
    assert tr.provenance_item(10, 20)["status"] == "warn"
    failing = tr.check_event({"gates": [{"id": "package_structure", "status": "fail", "summary": "关系写法有误",
                                         "blocking": True}]}, None)
    assert failing["passed"] is False and failing["items"][0]["value"] == "关系写法有误"


def test_materials_grouped_by_folder():
    map_data = {"read_pct": 50, "items": [
        {"path": "resource/others/a.pdf", "read_pct": 100, "counts": {}},
        {"path": "resource/others/b.pdf", "read_pct": 0, "counts": {"objects": 0}},
        {"path": "resource/others/c.pdf", "read_pct": 0, "counts": {"rules": 2}},
        {"path": "resource/others/d.md", "read_pct": 0, "counts": {}},
    ]}
    sources = {"resource/others/a.pdf": {"kind": "kb", "folder": "规程/一次网"},
               "resource/others/b.pdf": {"kind": "kb", "folder": "规程/一次网"},
               "resource/others/c.pdf": {"kind": "upload"}}
    assert tr.materials_event(map_data, sources, done=False) == {"groups": [
        {"name": "规程/一次网", "used": 1, "total": 2},
        {"name": "上传的资料", "used": 1, "total": 1},
        {"name": "其他资料", "used": 0, "total": 1},
    ], "read_pct": 50, "done": False}
    assert tr.materials_used(map_data) == (2, 4)
    assert tr.text_state({"state": "waiting"}) == "pending"
    assert tr.text_state({"state": "unsupported"}) == "failed"
    assert tr.text_state(None) == "converted"
    assert tr.read_level(40) == "partial"


def test_changes_sentences_and_results():
    before = tr.snapshot([{"id": "object:泵", "kind": "object", "key": "泵", "name": "泵", "updated_at": "1"},
                          {"id": "rule:超限", "kind": "rule", "key": "超限", "name": "失水率超限上报",
                           "updated_at": "1"},
                          {"id": "metric:旧", "kind": "metric", "key": "旧", "name": "旧指标", "updated_at": "1"}])
    after = tr.snapshot([{"id": "object:泵", "kind": "object", "key": "泵", "name": "泵", "updated_at": "1"},
                         {"id": "rule:超限", "kind": "rule", "key": "超限", "name": "失水率超限上报",
                          "updated_at": "2"},
                         {"id": "operation:a", "kind": "operation", "key": "a", "name": "分段关阀", "updated_at": "2"},
                         {"id": "rule:b", "kind": "rule", "key": "b", "name": "b", "updated_at": "2"}])
    diff = tr.entries_diff(before, after)
    assert tr.changes_event(diff) == {
        "added": {"operations": 1, "rules": 1},
        "added_items": [{"type": "operation", "key": "a", "name": "分段关阀"}, {"type": "rule", "key": "b", "name": "b"}],
        "modified": [{"type": "rule", "key": "超限", "name": "失水率超限上报", "summary": "修改「失水率超限上报」"}],
        "removed": [{"type": "metric", "key": "旧", "name": "旧指标"}]}
    counts = {"objects": 1, "operations": 1, "rules": 2, "metrics": 0, "scripts": 0}
    sentence = tr.step_sentence("objects", counts=counts, diff=diff, base_label="v1.2.0")
    assert sentence == "提取对象：1 个，和 v1.2.0 一致。"
    assert tr.step_sentence("operations", counts=counts, diff=diff) == "提取操作：新增「分段关阀」。"
    sentence = tr.step_sentence("rules_metrics", counts=counts, diff=diff)
    assert sentence == "提取规则与指标：新增 1 条规则，修改「失水率超限上报」。"
    assert tr.step_result("operations", counts=counts, diff=diff) == "+1"
    assert tr.step_result("objects", counts=counts, diff=diff) == "1"
    assert tr.step_result("research", counts=counts, diff=diff, materials=(16, 46)) == "16 份"
    sentence = tr.step_sentence("research", counts=counts, diff=diff, materials=(16, 46))
    assert sentence == "资料分析：46 份资料，选用 16 份。"
    assert tr.names_text(["a", "b", "c", "d"]) == "「a」「b」「c」等 4 个"
    assert tr.counts_delta(counts, {"objects": 1, "operations": 0}) == {"operations": 1, "rules": 2}
    assert tr.counts_delta(counts, None) == {}


def test_anchors_keep_material_names_with_brackets_and_spaces():
    paths = ["resource/others/规程（2024 修订）.pdf", "resource/others/规程.pdf", "resource/excel/台账.xlsx"]
    sources = ["resource/others/规程（2024 修订）.pdf 第 12 页：超过 1% 上报",
               "ontology/rule/超限上报.md：超过 1.5% 上报",
               "resource/others/规程.pdf#page:3。", "resource/excel/台账.xlsx#sheet:泵!A1，见表头"]
    assert tr.source_anchors(sources, paths) == ["file:resource/others/规程（2024 修订）.pdf#p:12",
                                                 "file:resource/others/规程.pdf#p:3",
                                                 "file:resource/excel/台账.xlsx#sheet:泵!A1"]
    assert tr.source_anchors(sources, []) == []
    # the pattern alone cuts such a name at the bracket; with the paths known it is kept whole
    text = "见 resource/others/规程（2024 修订）.pdf#p:2 和 resource/others/附录.pdf"
    assert tr.anchors_in(text) == ["file:resource/others/规程", "file:resource/others/附录.pdf"]
    assert tr.anchors_in(text, paths=paths) == ["file:resource/others/规程（2024 修订）.pdf#p:2",
                                                "file:resource/others/附录.pdf"]


def test_blueprint_decision_question():
    question = {"id": "q1", "title": "上报线按哪个口径？", "background": "现有规则和修订版不一样。", "category": "冲突",
                "options": [{"id": "A", "label": "按修订版", "effect": "改规则"},
                            {"id": "B", "label": "保留现有", "effect": "不改"}],
                "recommended": "A", "sources": ["resource/others/规程.pdf 第 3 页：…"], "answer": None}
    assert tr.blueprint_question(question, paths=["resource/others/规程.pdf"]) == {
        "title": "上报线按哪个口径？", "background": "现有规则和修订版不一样。",
        "anchors": ["file:resource/others/规程.pdf#p:3"],
        "options": [{"id": "A", "label": "按修订版", "recommended": True},
                    {"id": "B", "label": "保留现有", "recommended": False}],
        "allow_custom": True, "multi": False}
    # sources that are ontology entries give no anchor; the question stays
    entries_only = {**question, "sources": ["object/补水泵.md#对象描述", "object/补水箱.md#关联对象"]}
    assert tr.blueprint_question(entries_only, paths=["resource/others/规程.pdf"])["anchors"] == []


def test_words_that_wait_for_the_user_and_decision_tickets():
    assert tr.asks_user("还有 1 个要你定：补水泵归哪？等你回答后我照着改。")
    assert tr.asks_user("请确认上报线按 1% 执行。")
    assert not tr.asks_user("已完成校验，写入 设备 等条目。")
    assert tr.decision_ticket("q12") == "决定 12"


def test_a_card_and_its_registered_decision_meet_by_title_and_option_label():
    decision = {"id": "q1", "title": "4 条旧版规则怎么处理？", "recommended": "A", "answer": None,
                "options": [{"id": "A", "label": "删除旧版"}, {"id": "B", "label": "只删一条"},
                            {"id": "C", "label": "全部保留"}]}
    card = [{"id": "0.0", "label": "删除旧版", "recommended": True}, {"id": "0.1", "label": "只删一条"},
            {"id": "0.2", "label": "全部保留"}]
    assert tr.open_decision([decision], "4 条旧版规则怎么处理？") is decision
    assert tr.open_decision([{**decision, "answer": {"option_id": "A"}}], "4 条旧版规则怎么处理？") is None
    assert tr.open_decision([decision], "别的问题") is None
    # the card's option → the list's option; the list's own ids pass through; words go as words
    assert tr.decision_reply(card, decision, {"option_id": "0.1"}) == {"option_id": "B"}
    assert tr.decision_reply(card, decision, {"option_id": "A"}) == {"option_id": "A"}
    assert tr.decision_reply(card, decision, {"custom_text": "先放着"}) == {"custom_text": "先放着"}
    assert tr.decision_reply([{"id": "0.3", "label": "改成新版（推荐）"}], decision, {"option_id": "0.3"}) == {
        "custom_text": "改成新版"}
    # and back: an answer given in the engine's inbox closes the card on the card's option
    assert tr.card_answer(card, decision, {"option_id": "C", "by": "user"}) == {"option_id": "0.2"}
    assert tr.card_answer(card, decision, {"custom_text": "先放着"}) == {"custom_text": "先放着"}
