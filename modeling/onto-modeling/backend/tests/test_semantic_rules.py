"""语义检查里按写法能判定的部分（semantic_rules.py）：脚本先查，问题记进语义检查的问题目录，和模型查的合并成一份报告。

起因：语义检查有几项的判据本来就是写死的匹配条件（参数名在不在逻辑里、同名属性的取值/单位/公式、哪个操作输出了
哪个对象），交给模型更慢、结果不稳定，还和规则检查重复报。另有两项由脚本先筛候选、模型只判候选。数据全部合成。
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app import config
from app.kernel_guards import _guard_common as guards

TOOLKIT = Path(config.ASSETS_DIR) / "workspace-toolkit"
SCRIPTS = TOOLKIT / "scripts"
TABLE_HEAD = "| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |\n|---|---|---|---|---|---|---|\n"

STORE = """# 对象描述
合成门店
# 对象别名
合成店铺
# 英文名称
SynStore
# 数据来源
syn_store
# 对象属性清单
{head}| 门店编号 | store_id | 编号 | 是 | 字符串 | 无 | 无 |
| 门店状态 | store_status | 状态 | 否 | 枚举 | 无 | 取值：营业 / 停业 |
| 营业面积 | area | 面积 | 否 | 小数 | 无 | 单位：平方米 |
# 关联对象
- 当前对象 → 包含 → [[合成补货单]]
"""

ORDER = """# 对象描述
合成补货单
# 对象别名
无
# 英文名称
SynOrder
# 数据来源
无
# 对象属性清单
{head}| 补货单号 | order_no | 单号 | 是 | 字符串 | 无 | 无 |
| 门店编号 | store_id | 门店 | 否 | 字符串 | 无 | 无 |
| 单据状态 | order_status | 状态 | 否 | 枚举 | 无 | 取值：草稿 / 已提交 |
| 日均销量 | daily_qty | 销量 | 否 | 小数 | 无 | 无 |
| 建议量 | advice_qty | 建议 | 否 | 小数 | 无 | 派生：由 [[合成补货]] 写入；公式 = 日均销量 * 周期天数 |
# 关联对象
- 当前对象 → 待审 → [[合成审批]]
"""

APPROVAL = """# 对象描述
合成审批
# 对象别名
无
# 英文名称
SynApproval
# 数据来源
无
# 对象属性清单
{head}| 审批号 | approval_no | 审批 | 是 | 字符串 | 无 | 无 |
| 审批状态 | approval_status | 状态 | 否 | 枚举 | 无 | 无 |
"""

REGION = """# 对象描述
合成区域
# 对象别名
无
# 英文名称
SynRegion
# 数据来源
syn_region
# 对象属性清单
{head}| 区域编号 | region_id | 编号 | 是 | 字符串 | 无 | 无 |
| 营业面积 | area | 面积 | 否 | 小数 | 无 | 单位：平方千米 |
| 门店状态 | store_status | 状态 | 否 | 枚举 | 无 | 取值：营业 / 停业 / 装修 |
"""

LOG = """# 对象描述
合成日志
# 对象别名
无
# 英文名称
SynLog
# 数据来源
无
# 对象属性清单
{head}| 日志号 | log_id | 编号 | 是 | 字符串 | 无 | 无 |
"""

STOCK = """# 对象描述
合成库存
# 对象别名
无
# 英文名称
SynStock
# 数据来源
无
# 对象属性清单
{head}| 库存编号 | stock_id | 编号 | 是 | 字符串 | 无 | 无 |
"""

REPLENISH = """# 业务描述
合成补货
# 与operation的关联
- 被operation调用 > 无
- 调用operation > 无
# 与object的关联
- 输入数据的对象：[[合成门店]]、[[合成审批]]、[[合成库存]]
- 输出数据的对象：[[合成补货单]]、[[合成日志]]
- 支撑数据的对象：无
# 输入
| 参数名称 | 描述 | 输入源 |
|---|---|---|
| 门店编号 | 门店 | [[合成门店]] |
| 门店面积 | 面积 | [[合成门店]].area |
| 补货周期 | 周期 | 外部 |
# 输出
| 参数名称 | 描述 |
|---|---|
| 补货数量 | 数量 |
| 补货说明 | 说明 |
# 逻辑描述
按门店编号读取 [[合成门店]] 的「营业面积」和「开业日期」，area 作为参考。
IF [[合成审批]] 的「审批状态」 等于 "通过" THEN 继续
if [[合成补货单]].order_status == "草稿" then 可能要重算
- if a > 1 then
  - if b > 1 then
    - if c > 1 then
      - if d > 1 then 补货数量 = [[合成库存]] 的余量
生成 [[合成补货单]]。
"""


@pytest.fixture
def rules(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("semantic_rules")


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "ws"
    for folder, docs in {"object": {"合成门店": STORE, "合成补货单": ORDER, "合成审批": APPROVAL, "合成区域": REGION,
                                    "合成日志": LOG, "合成库存": STOCK},
                         "operation": {"合成补货": REPLENISH}}.items():
        (root / "ontology" / folder).mkdir(parents=True)
        for name, text in docs.items():
            (root / "ontology" / folder / f"{name}.md").write_text(text.format(head=TABLE_HEAD), encoding="utf-8")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def cli(rules, capsys):
    issues = rules.si

    def run(module, *argv: str) -> tuple[int, str]:
        code = (issues if module == "issues" else rules).main(list(argv))
        return code, capsys.readouterr().out.strip()

    return run


def _scan(cli, *extra: str, mode: str = "full") -> tuple[str, list[dict]]:
    run = cli("issues", "init", "--mode", mode)[1]
    code, out = cli("rules", "scan", "--dir", run, *extra)
    assert code == 0, out
    merged = json.loads(cli("issues", "merge", "--dir", run)[1])
    return run, merged


def _messages(items: list[dict], category: str) -> list[str]:
    return [item["message"] for item in items if item["category"] == category]


def test_parameters_missing_from_logic_are_candidates_not_issues(cli, project):
    run, merged = _scan(cli)
    assert not _messages(merged, "参数未使用") and not _messages(merged, "输出不可达")
    out = cli("rules", "candidates", "--dir", run, "--check", "输入参数使用")[1]
    # 门店编号直接出现；门店面积的输入源列 area 出现；补货周期没出现
    assert out.splitlines()[1:] == ["1. operation/合成补货.md：「补货周期」"]
    out = cli("rules", "candidates", "--dir", run, "--check", "输出可推导性")[1]
    assert out.splitlines()[1:] == ["1. operation/合成补货.md：「补货说明」"]


def test_outputs_produced_by_called_sub_operations_are_not_candidates(rules, project):
    sub = (REPLENISH.replace("合成补货\n# 与operation", "合成说明生成\n# 与operation")
           .split("# 逻辑描述")[0] + "# 逻辑描述\n生成补货说明。\n")
    (project / "ontology" / "operation" / "合成说明生成.md").write_text(sub, encoding="utf-8")
    path = project / "ontology" / "operation" / "合成补货.md"
    path.write_text(REPLENISH.replace("生成 [[合成补货单]]。", "调用[[合成说明生成]]逻辑文档。\n生成 [[合成补货单]]。"),
                    encoding="utf-8")
    docs = rules.oc.load_ontology(project / "ontology")
    found = rules.parameter_candidates(docs["合成补货"], docs, rules._attribute_index(docs))
    assert "输出可推导性" not in found and found["输入参数使用"] == ["补货周期"]


def test_output_object_never_mentioned_in_logic(cli, project):
    _, merged = _scan(cli)
    assert _messages(merged, "对象关联不合理") == [
        "[[合成日志]] 列在「输出数据的对象」里，逻辑描述却没有提到它，看不出这个操作改了它"]


def test_style_rules_cover_four_mechanical_items(cli, project):
    _, merged = _scan(cli)
    style = _messages(merged, "风格不规范")
    assert any(text.startswith("逻辑关键字要小写") for text in style)
    assert any(text.startswith("条件里用符号代替中文比较词") and "等于" in text for text in style)
    assert any(text.startswith("条件嵌套 4 层") for text in style)
    assert any(text.startswith("逻辑描述里有口语词（可能）") for text in style)
    nesting = next(item for item in merged if item["message"].startswith("条件嵌套"))
    assert nesting["severity"] == "警告"


def test_lifecycle_without_table_or_producer(cli, project):
    _, merged = _scan(cli)
    lifecycle = {item["file"]: item for item in merged if item["category"] == "生命周期缺陷"}
    assert "审批状态" in lifecycle["object/合成审批.md"]["message"]
    assert lifecycle["object/合成库存.md"]["message"].startswith("[[合成补货]] 用到这个对象")
    assert "object/合成补货单.md" not in lifecycle  # 业务入口直接交付，无需下游操作读取
    assert "object/合成门店.md" not in lifecycle and "object/合成区域.md" not in lifecycle


def test_lifecycle_skips_objects_bound_to_a_table(rules, project):
    path = project / "ontology" / "object" / "合成审批.md"
    path.write_text(APPROVAL.replace("# 数据来源\n无", "# 数据来源\nsyn_approval").format(head=TABLE_HEAD),
                    encoding="utf-8")
    docs = rules.oc.load_ontology(project / "ontology")
    assert not [item for item in rules.check_lifecycle(docs, None) if item["file"] == "object/合成审批.md"]


def test_same_name_attributes_with_different_caliber(cli, project):
    _, merged = _scan(cli)
    caliber = {item["message"].split("」", 1)[0]: item for item in merged if item["category"] == "语义口径不一致"}
    area = caliber["同名属性「营业面积"]
    assert "单位不一致" in area["message"] and area["confidence"] == "high"
    assert area["file"] == "object/合成区域.md, object/合成门店.md"
    assert "取值不一致" in caliber["同名属性「门店状态"]["message"]
    assert "同名属性「门店编号" not in caliber


def test_identifiers_and_references_are_not_compared(rules, project):
    path = project / "ontology" / "object" / "合成区域.md"
    extra = ("| 门店编号 | store_id | 门店 | 否 | 字符串 | 无 | 取值：S01 / S02 |\n"
             "| 门店状态2 | status2 | 状态 | 否 | 枚举 | 无 | 引用 [[合成门店]].store_status |\n")
    path.write_text(REGION.format(head=TABLE_HEAD) + extra, encoding="utf-8")
    docs = rules.oc.load_ontology(project / "ontology")
    names = [item["message"].split("」", 1)[0] for item in rules.check_caliber(docs, None)]
    assert "同名属性「门店编号" not in names


def test_formula_written_as_a_sentence_is_not_checked(rules, project):
    path = project / "ontology" / "object" / "合成补货单.md"
    path.write_text(ORDER.replace("公式 = 日均销量 * 周期天数", "公式 = 按门店汇总，筛选状态=有效")
                    .format(head=TABLE_HEAD), encoding="utf-8")
    docs = rules.oc.load_ontology(project / "ontology")
    assert rules.check_formula_variables(docs, None) == []


def test_formula_variable_not_found(cli, project):
    _, merged = _scan(cli)
    assert _messages(merged, "派生属性未声明") == [
        "属性「建议量」的公式里「周期天数」在本对象、公式链接的对象和写入它的操作里都找不到"]


def test_formula_variables_from_the_writing_operation_and_functions_are_known(rules, project):
    path = project / "ontology" / "object" / "合成补货单.md"
    path.write_text(ORDER.replace("公式 = 日均销量 * 周期天数", "公式 = ceil(日均销量 * 营业面积 / 补货周期)")
                    .format(head=TABLE_HEAD), encoding="utf-8")
    docs = rules.oc.load_ontology(project / "ontology")
    assert rules.check_formula_variables(docs, None) == []  # 营业面积来自操作的输入对象，补货周期是操作的输入参数


def test_relation_candidates_skip_supported_relations(cli, project):
    run, _ = _scan(cli)
    code, out = cli("rules", "candidates", "--dir", run, "--check", "关联对象数据支撑")
    assert code == 0
    assert "合成补货单 -待审→ 合成审批" in out
    assert "合成门店 -包含→ 合成补货单" not in out  # 补货单里有门店的主键


def test_join_declared_on_the_other_end_counts_as_support(rules, project):
    path = project / "ontology" / "object" / "合成审批.md"
    docs = rules.oc.load_ontology(project / "ontology")
    assert len(rules.relation_candidates(docs, {}, None)) == 1
    # 另一端声明了关联字段（字段名和主键不同名，靠不上「一端有另一端的主键」）
    path.write_text(APPROVAL.format(head=TABLE_HEAD) + "| 关联单 | order_ref | 单号 | 否 | 字符串 | 无 | 无 |\n"
                    "# 关联对象\n- [[合成补货单]] → 待审（order_no → order_ref） → 当前对象\n", encoding="utf-8")
    docs = rules.oc.load_ontology(project / "ontology")
    assert rules.relation_candidates(docs, {}, None) == []


def test_field_candidates_skip_known_names_and_values(cli, project):
    run, _ = _scan(cli)
    out = cli("rules", "candidates", "--dir", run, "--check", "字段引用")[1]
    assert "「开业日期」，同一行的对象 [[合成门店]]" in out
    saved = json.loads((project / run / "candidates.json").read_text(encoding="utf-8"))
    assert [item["term"] for item in saved["字段引用"]] == ["开业日期", "通过"]  # 属性名、取值、参数名都不算候选


def test_candidates_without_scan_fall_back_to_full_check(cli, project):
    run = cli("issues", "init")[1]
    code, out = cli("rules", "candidates", "--dir", run, "--check", "字段引用")
    assert code == 0 and "按本项原文逐条判断" in out
    assert cli("rules", "candidates", "--dir", run, "--check", "规则冲突检测")[0] == 2


def test_incremental_scope_only_reports_target_documents(cli, project):
    _, merged = _scan(cli, "--files", "合成区域")
    assert {item["category"] for item in merged} == {"语义口径不一致"}


def test_scan_marks_the_script_part_done(cli, project):
    run, _ = _scan(cli)
    out = cli("issues", "status", "--dir", run, "--parts", "script")[1]
    assert "脚本检查（script）：已标完成" in out


def test_change_mode_records_only_new_issues(cli, project):
    # 作为内部步骤时，新增的输出仍应检查是否有其他条目使用。
    (project / "ontology" / "operation" / "合成汇总.md").write_text(
        "# 与operation的关联\n- 调用operation > [[合成补货]]\n# 逻辑描述\n调用[[合成补货]]逻辑文档。", encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com",
                                                 "commit", "-qm", "base"]):
        subprocess.run([shutil.which("git"), *args], cwd=project, check=True, capture_output=True, shell=False, timeout=60)
    path = project / "ontology" / "operation" / "合成补货.md"
    text = (path.read_text(encoding="utf-8")
            .replace("[[合成补货单]]、[[合成日志]]", "[[合成补货单]]、[[合成日志]]、[[合成区域]]")
            .replace("生成 [[合成补货单]]。", "if a 小于 b then 跳过\n生成 [[合成补货单]]。"))
    path.write_text(text, encoding="utf-8")
    _, merged = _scan(cli, "--files", "合成补货", "--base", "HEAD", mode="change")
    # 中文比较词原来就有，多一处示例不算新问题；新加的输出对象逻辑里没提到、也没人用，是改动带来的
    assert sorted((item["category"], item["file"], item["origin"]) for item in merged) == [
        ("对象关联不合理", "operation/合成补货.md", "change"), ("生命周期缺陷", "object/合成区域.md", "change")]
    assert all("_key" not in item for item in merged)


def test_change_mode_requires_base_and_regression_mode_is_refused(cli, project):
    run = cli("issues", "init", "--mode", "change")[1]
    assert cli("rules", "scan", "--dir", run)[0] == 2
    run = cli("issues", "init", "--mode", "regression")[1]
    assert cli("rules", "scan", "--dir", run)[0] == 2


def test_rejects_option_like_base(cli, project):
    run = cli("issues", "init", "--mode", "change")[1]
    code, out = cli("rules", "scan", "--dir", run, "--base=--output=x")
    assert code == 2 and "版本写法不对" in out


def test_guards_let_the_scan_commands_through(project, monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    run = ".ontology-state/semantic/20260101-000000-abcd"
    (project / run).mkdir(parents=True)
    script = "python3 .claude/scripts/semantic_rules.py"
    commands = [f"{script} scan --dir {run}", f"{script} scan --dir {run} --files 合成补货 --base HEAD~1",
                f"{script} candidates --dir {run} --check 字段引用"]
    for guard in ("lock", "scope", "toolset", "resource"):
        for command in commands:
            call = {"cwd": str(project), "tool_name": "Bash", "tool_input": {"command": command}}
            assert guards.check(guard, call) is None, (guard, command)


def test_manifest_and_timeline_know_the_script():
    import yaml

    from app.services.session_host import timeline

    manifest = yaml.safe_load((TOOLKIT / "manifest.yaml").read_text(encoding="utf-8"))
    assert "semantic_rules.py" in manifest["contributes"]["scripts"]
    assert "semantic_rules" in timeline._SCRIPT_LABELS
