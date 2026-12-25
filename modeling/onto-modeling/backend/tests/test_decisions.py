"""决定清单（ADR-0113）：各步要用户做的业务判断先登记、再问；答了的随消息带给助手，落实后标记。

- 登记检查：落点存在、类型四选一、冲突要两处出处、选项写明改动、推荐项与把握、给用户看的文字没有内部写法；
- 同一落点同一类型：答过的直接给答案，登记过没答的给原登记号，不新建；
- 记假设、写回回答（选项或用户的说法）、标记落实；已定的决定一段话带给助手；
- 资料分析重写蓝图时，登记来的问题原样留着。

测试数据全部为合成内容。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app import config
from app.services.packs import contracts
from tests.proc import run as run_cmd

SCRIPTS = Path(config.ASSETS_DIR) / "workspace-toolkit" / "scripts"
OBJECT = """# 对象描述
合成门店

# 对象属性清单
| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |
| --- | --- | --- | --- | --- | --- | --- |
| 门店编号 | store_id | 编号 | 是 | 字符串 | | |
| 月销售额 | month_sales | 每天销售额加总 | 否 | 数字 | | |

# 关联对象
无
"""


def dec():
    return contracts.default().load("decisions")


def bp():
    return contracts.default().load("blueprint")


def question(**overrides) -> dict:
    item = {
        "title": "门店月销售额要建成指标，还是留作门店的属性？",
        "background": "资料只写了怎么算，没写在哪里用。",
        "target": {"kind": "attribute", "name": "门店", "attribute": "月销售额"},
        "category": "取舍",
        "sources": ["resource/补货管理办法.docx#p:3"],
        "options": [{"label": "留作属性", "effect": "属性加派生标签，公式不变"},
                    {"label": "建成指标", "effect": "删掉这个属性，新建一个指标"}],
        "recommended": "建成指标",
        "confidence": 0.7,
    }
    item.update(overrides)
    return item


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "ontology" / "object").mkdir(parents=True)
    (tmp_path / "ontology" / "object" / "门店.md").write_text(OBJECT, encoding="utf-8")
    (tmp_path / "research").mkdir()
    (tmp_path / "research" / "20261129-补货.md").write_text("# 业务项\n- 补货单：门店提交\n", encoding="utf-8")
    return tmp_path


def test_register_checks_target_and_wording(root):
    module = dec()
    cases = [
        (question(target={"kind": "object", "name": "仓库"}), "找不到对象「仓库」"),
        (question(target={"kind": "attribute", "name": "门店", "attribute": "面积"}), "没有属性「面积」"),
        (question(target={"kind": "item", "name": "配送单"}), "资料分析报告和数据表里都找不到「配送单」"),
        (question(category="其他"), "类型只能是"),
        (question(category="冲突"), "冲突类要写至少两处出处"),
        (question(options=[{"label": "要", "effect": "建"}]), "选项要"),
        (question(options=[{"label": "要", "effect": "建"}, {"label": "不要", "effect": ""}]), "没写对知识包的改动"),
        (question(recommended="都行"), "推荐项要是其中一个选项"),
        (question(conservative="建成指标"), "最稳妥的选项要是推荐项以外的一个选项"),
        (question(confidence=None), "把握"),
        (question(background=""), "资料为什么答不了"),
        (question(options=[{"label": "增量", "effect": "只补缺的"}, {"label": "重做", "effect": "清空重来"}],
                  recommended="增量"), "是处理方式，不是业务判断"),
        (question(title="语义检查的 6 个问题要处理哪些？"), "有检查项名称"),
        (question(title="[未完成项] 门店的数据来源怎么写？"), "有检查项名称"),
        (question(title="ontology/object/门店.md 里的 month_sales 怎么处理？"), "有文件位置"),
        (question(title="ITEM-07 要不要建？"), "有内部编号"),
        (question(background="检查报了参数未使用"), "有检查项名称"),
        (question(title="month_sales 要不要建成指标？"), "有英文字段名"),
    ]
    for item, expected in cases:
        results, failed = module.register(root, {"questions": [item]})
        assert failed and results[0][0] == "error" and expected in results[0][2], (item, results)
    assert bp().load(root) is None or not bp().load(root).get("questions")
    # 数据表的表名也算业务项（还没建成对象的表）
    (root / ".ontology-state").mkdir(exist_ok=True)
    (root / ".ontology-state" / "table-headers.json").write_text('{"配送单": ["单号"]}', encoding="utf-8")
    ok, failed = module.register(root, {"questions": [question(target={"kind": "item", "name": "配送单"})]})
    assert not failed and ok[0][0] == "ok"
    # 业务里常见的英文和词（app、Excel、数据 Schema、生命周期、命名不一致）不算内部写法；范围类落点不查
    for text in ("手机app下单的订单要不要单独建对象？", "Excel 表里的金额是含税的吗？", "客户生命周期阶段怎么划分？",
                 "两份资料命名不一致，以哪个为准？", "按 10kV 和 35kV 分开建吗？", "风控规则检查要不要建成规则？"):
        assert module.user_text_problems(text) == [], text
    ok, failed = module.register(root, {"questions": [
        question(title="门店的 SKU 数要不要单独建成指标？", target={"kind": "scope"})]})
    assert not failed and ok[0][0] == "ok"


def test_same_target_is_not_asked_twice(root):
    module = dec()
    results, failed = module.register(root, {"origin": "提取对象", "questions": [question()]})
    assert not failed
    status, label, card = results[0]
    assert (status, label) == ("ok", "决定 1")
    # 推荐项排第一、带「（推荐）」；小标题是登记号
    assert card == {"question": question()["title"], "header": "决定 1", "multiSelect": False,
                    "options": [{"label": "建成指标（推荐）", "description": "删掉这个属性，新建一个指标"},
                                {"label": "留作属性", "description": "属性加派生标签，公式不变"}]}
    saved = bp().load(root)["questions"][0]
    assert saved["origin"] == "提取对象" and saved["recommended"] == "A" and saved["sources"]
    # 换个说法再登记：还没答 → 原登记号
    again, _ = module.register(root, {"questions": [question(title="月销售额怎么建？")]})
    assert again[0][:2] == ("pending", "决定 1")
    assert len(bp().load(root)["questions"]) == 1
    # 答了 → 直接给答案，不问
    assert module.record_answer(root, "q1", label="建成指标（推荐）", by="user")
    decided, _ = module.register(root, {"questions": [question()]})
    assert decided[0] == ("decided", "决定 1", "建成指标")
    # 只有分类不同，题目、落点、依据和选项均相同，沿用原回答。
    repeated, _ = module.register(root, {"questions": [question(category="含义")]})
    assert repeated[0] == ("decided", "决定 1", "建成指标")
    other, _ = module.register(root, {"questions": [question(category="含义", title="合成指标按哪个范围统计？")]})
    assert other[0][:2] == ("ok", "决定 2")
    revised, _ = module.register(root, {"questions": [question(background="合成依据变化")]})
    assert revised[0][:2] == ("ok", "决定 3")
    assert not module.record_chat_reply(root, "我选留作属性")  # 同名选项同时命中两道题
    assert not module.record_chat_reply(root, "已答，请关闭")


@pytest.mark.parametrize("text", [
    "决定 1：这两个选项有什么区别？",
    "决定1: 请解释一下这两个选项",
    "决定 1：先不要选，等我核实",
    "决定 1：我选建成指标，可以吗？",
    "决定 1：已答，请关闭",
    "决定 1：合成自由答复",
])
def test_ticket_alone_does_not_turn_chat_into_an_answer(root, text):
    module = dec()
    module.register(root, {"questions": [question()]})
    before = bp().load(root)
    assert not module.record_chat_reply(root, text)
    assert bp().load(root) == before


def test_numbered_choice_only_answers_the_matching_open_question(root):
    module = dec()
    module.register(root, {"questions": [question(), question(background="合成依据变化")]})
    assert not module.record_chat_reply(root, "我选建成指标")
    assert module.record_chat_reply(root, "决定 2：建成指标。")
    assert not module.record_chat_reply(root, "决定 2：留作属性")
    first, second = bp().load(root)["questions"]
    assert not first.get("answer")
    assert second["answer"]["option_id"] == "A" and second["answer"]["by"] == "user"


def test_verified_custom_reply_still_requires_a_real_answer(root):
    module = dec()
    module.register(root, {"questions": [question()]})
    item = {"question_id": "q1", "title": question()["title"]}
    with pytest.raises(module.DecisionError):
        module.reply(root, {"answers": [{**item, "custom_text": "这两个选项有什么区别？"}]})
    assert not bp().load(root)["questions"][0].get("answer")
    module.reply(root, {"answers": [{**item, "custom_text": "合成答复，按月汇总"}]})
    assert bp().load(root)["questions"][0]["answer"]["custom_text"] == "合成答复，按月汇总"


def test_answers_assumptions_and_applied(root):
    module = dec()
    module.register(root, {"questions": [question()]})
    # 用户写了自己的说法
    assert module.record_answer(root, "q1", custom_text="按月汇总，放到指标里", by="user")
    with pytest.raises(module.DecisionError):
        item = {"question_id": "q1", "title": question()["title"], "custom_text": "合成答复"}
        module.reply(root, {"answers": [item]})
    assert not module.record_answer(root, "q1", label="留作属性")  # 答过的不覆盖
    draft = {"questions": [question(category="含义", title="合成指标如何统计？")]}
    assumed, failed = module.register(root, draft, assume=True)
    assert not failed and assumed[0] == ("ok", "决定 2", "建成指标")
    doc = bp().load(root)
    assert doc["questions"][1]["assumption"] is True and doc["questions"][1]["answer"]["by"] == "auto"
    line = module.decisions_line(doc)
    assert "决定 1｜门店 · 月销售额｜按月汇总，放到指标里" in line
    assert "决定 2｜门店 · 月销售额｜建成指标（假设）" in line
    assert "还没落到文档里：决定 1、决定 2" in line
    done, missing = module.mark_applied(root, ["决定1", "决定 9"])
    assert done == ["决定 1"] and missing == ["决定 9"]
    unapplied = module.decided(bp().load(root), unapplied=True)
    assert [item.get("id") for item in unapplied] == ["q2"]
    # 待处理里改判：重新回答后要重新落实
    doc = bp().apply_edit(bp().load(root), {"mode": "draft", "answers": [{"question_id": "q1", "option_id": "B"}]})
    assert doc["questions"][0]["answer"]["by"] == "user" and doc["questions"][0]["applied"] is False


def test_research_rewrite_keeps_registered_questions(root):
    module = dec()
    module.register(root, {"questions": [question()]})
    module.record_answer(root, "q1", label="建成指标")
    draft = {"slices": [{"name": "全部"}], "terms": {"aligned": [], "ambiguous": []},
             "questions": [{"kind": "goal", "title": "目标对不上", "background": "合成", "suggested_goal": "合成目标"}]}
    doc = bp().from_draft(draft, bp().load(root))
    ids = [item["id"] for item in doc["questions"]]
    assert ids == ["q2", "q1"] and doc["questions"][1]["answer"]["option_id"] == "A"
    # 目标问题不进「已定的决定」
    assert [item["id"] for item in module.decided(doc)] == ["q1"]


def test_ticket_parsing():
    module = dec()
    assert module.ticket_of("决定 12") == "q12" and module.ticket_of("决定7 · 门店") == "q7"
    assert module.ticket_of("置信度 0.8") is None


def test_cli(root):
    (root / "draft.json").write_text(json.dumps({"origin": "校验", "questions": [
        question(), question(title="ontology/x.md 怎么办")]}, ensure_ascii=False), encoding="utf-8")
    cli = [sys.executable, str(SCRIPTS / "blueprint.py")]

    def run(*args):
        return run_cmd([*cli, *args], cwd=root, capture_output=True, text=True)

    asked = run("ask", "draft.json")
    lines = asked.stdout.strip().splitlines()
    assert asked.returncode == 1
    assert lines[0].startswith("ok:决定1:{") and json.loads(lines[0].split(":", 2)[2])["header"] == "决定 1"
    assert lines[1].startswith("error:第2题:")
    assert run("decisions").stdout == ""
    dec().record_answer(root, "q1", label="建成指标")
    assert run("decisions", "--unapplied").stdout.strip() == "决定1｜门店 · 月销售额｜建成指标"
    applied = run("applied", "决定1")
    assert applied.returncode == 0 and applied.stdout.strip() == "ok:决定1"
    assert run("decisions", "--unapplied").stdout == ""
    assert run("ask", "missing.json").returncode == 2
    # 原有子命令不受影响
    assert run("check").returncode == 0
