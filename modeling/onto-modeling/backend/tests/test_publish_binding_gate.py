"""发布前的数据绑定门禁（ADR-0007）：问题分级、修复入口、降级发布与审计。"""

import json
import zipfile
from pathlib import Path

import pytest

from app.services import publish as publish_service
from app.services import package_mapping, publish_checks
from app.services.workspace import WorkspaceError, WorkspaceManager, _git
from tests.publish_fixtures import complete_publish_stages
from tests.text_versions import write_text_versions

openpyxl = pytest.importorskip("openpyxl")

FIELDS_HEADER = (
    "# 对象属性清单\n"
    "| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 别名 | 规则 |\n"
    "| --- | --- | --- | --- | --- | --- | --- |\n"
)


def _publish(manager, pid, *args, **kwargs):
    """发布走 conftest 的内存 Hub，带合成的登录身份。"""
    return publish_service.publish_package(manager, pid, *args, token="synthetic-access", subject="scope_a", **kwargs)


def object_doc(source: str | None, columns: list[str]) -> str:
    rows = "".join(
        f"| 字段{i} | {name} | 合成字段 | {'是' if i == 0 else '否'} | 文本 | 无 | 无 |\n"
        for i, name in enumerate(columns)
    )
    head = "# 对象描述\n合成对象。\n\n# 对象别名\n无\n\n# 关联对象\n无\n\n# 英文名称\nOrder\n\n"
    return head + (f"# 数据来源\n{source}\n\n" if source is not None else "") + FIELDS_HEADER + rows


def write_schema(root: Path, sheets: dict[str, list[str]], purpose: str = "schema") -> None:
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for name, columns in sheets.items():
        workbook.create_sheet(name).append(columns)
    (root / "resource" / "excel").mkdir(parents=True, exist_ok=True)
    workbook.save(root / "resource" / "excel" / "结构.xlsx")
    write_text_versions(root)  # 资料区的 Excel 由多源连接器转成文本版，表头从文本版读（F4c）
    (root / "resource" / "materials.json").write_text(
        json.dumps({"resource/excel/结构.xlsx": {"purpose": purpose}}, ensure_ascii=False), encoding="utf-8"
    )


def write_object(root: Path, key: str, source: str | None, columns: list[str]) -> None:
    (root / "ontology" / "object").mkdir(parents=True, exist_ok=True)
    (root / "ontology" / "object" / f"{key}.md").write_text(object_doc(source, columns), encoding="utf-8")


# ---- 问题分级与候选表 ----


def test_declaration_without_any_table_is_unverifiable_not_blocking(tmp_path):
    write_object(tmp_path, "订单", "T_ORDER", ["ORDER_ID"])
    result = package_mapping.resolve_object_tables(tmp_path)
    assert not result["problems"]
    [issue] = result["issues"]
    assert issue["kind"] == "declared_unverifiable" and issue["blocking"] is False
    assert issue["declared"] == "T_ORDER"
    assert issue["message"] in result["warnings"]


def test_missing_declaration_blocks_with_ranked_candidates(tmp_path):
    write_schema(tmp_path, {
        "T_ORDER": ["ORDER_ID", "AMOUNT"],
        "T_ORDER_HIST": ["ORDER_ID"],
        "CUSTOMER_PROFILE": ["CUSTOMER_ID"],
    })
    write_object(tmp_path, "订单", "T_ORDR", ["ORDER_ID", "AMOUNT"])

    strict = package_mapping.resolve_object_tables(tmp_path)
    [issue] = strict["issues"]
    assert issue["kind"] == "declared_missing" and issue["blocking"] is True
    assert issue["message"] in strict["problems"]
    assert [c["table"] for c in issue["candidates"]] == ["T_ORDER", "T_ORDER_HIST"]
    assert issue["candidates"][0]["matched"] == 2

    lenient = package_mapping.resolve_object_tables(tmp_path, strict_declared=False)
    assert not lenient["problems"]
    assert lenient["issues"][0]["blocking"] is False


def test_declared_table_without_matching_column_suggests_other_tables(tmp_path):
    write_schema(tmp_path, {"T_STOCK": ["STOCK_ID"], "T_ORDER": ["ORDER_ID", "AMOUNT"]})
    write_object(tmp_path, "订单", "T_STOCK", ["ORDER_ID", "AMOUNT"])
    [issue] = package_mapping.resolve_object_tables(tmp_path)["issues"]
    assert issue["kind"] == "no_columns" and issue["table"] == "T_STOCK"
    assert [c["table"] for c in issue["candidates"]] == ["T_ORDER"]


# ---- 修复：改写「# 数据来源」声明 ----


def test_set_declared_source_replaces_bare_name_and_keeps_notes():
    text = object_doc("T_OLD\n\n> 按日汇总。", ["ORDER_ID"])
    out = package_mapping.set_declared_source(text, "T_ORDER")
    assert "# 数据来源\nT_ORDER\n\n> 按日汇总。\n\n# 对象属性清单" in out
    assert "T_OLD" not in out


def test_set_declared_source_keeps_sentence_as_note_and_drops_placeholder():
    sentence = object_doc("- 取自 `T_OLD` 的明细（按月）。", ["ORDER_ID"])
    out = package_mapping.set_declared_source(sentence, "")
    assert "# 数据来源\n无\n> 取自 `T_OLD` 的明细（按月）。\n" in out

    placeholder = object_doc("{待填写：真实数据表名}", ["ORDER_ID"])
    out = package_mapping.set_declared_source(placeholder, "T_ORDER")
    assert "# 数据来源\nT_ORDER\n\n# 对象属性清单" in out and "待填写" not in out


def test_set_declared_source_inserts_missing_section_after_english_name():
    out = package_mapping.set_declared_source(object_doc(None, ["ORDER_ID"]), "T_ORDER")
    assert "# 英文名称\nOrder\n\n# 数据来源\nT_ORDER\n\n# 对象属性清单" in out
    bare = package_mapping.set_declared_source(FIELDS_HEADER, "T_ORDER")
    assert bare.startswith("# 数据来源\nT_ORDER\n\n# 对象属性清单")


# ---- 工作区：体检、修复入口、降级发布与审计 ----


@pytest.fixture()
def manager(tmp_path: Path, monkeypatch) -> WorkspaceManager:
    assets = tmp_path / "assets"
    (assets / "workspace-toolkit" / "templates").mkdir(parents=True)
    (assets / "workspace-rules.md").write_text("# rules", encoding="utf-8")
    (assets / "resource-template" / "others").mkdir(parents=True)
    instance = WorkspaceManager(tmp_path / "data", assets)
    # 绑定门禁不依赖交互式资产链接，也能在无符号链接权限的环境验证。
    monkeypatch.setattr(instance, "_mount_assets", lambda root, packs=None: None)
    return instance


def commit_all(root: Path) -> None:
    """发布与体检都基于 HEAD 提交：测试里直接写盘的内容先提交（相当于 agent 的阶段提交）。"""
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "test: synthetic fixture")


def gated_project(manager: WorkspaceManager) -> tuple[str, Path]:
    """T_ORDER 可绑；「客户」声明了不存在的表；另有一份未标 schema 的表格资料。"""
    pid = manager.create_project("发布门禁")["id"]
    root = manager.project_root(pid)
    write_schema(root, {"T_ORDER": ["ORDER_ID", "AMOUNT"], "T_CUSTOMER": ["CUSTOMER_ID", "NAME"]})
    (root / "resource" / "others").mkdir(parents=True, exist_ok=True)
    (root / "resource" / "others" / "附表.csv").write_text("A,B\n", encoding="utf-8")
    write_object(root, "订单", "T_ORDER", ["ORDER_ID", "AMOUNT"])
    write_object(root, "客户", "T_CLIENT", ["CUSTOMER_ID", "NAME"])
    complete_publish_stages(root, commit=False)  # 发布前必经的建模阶段
    commit_all(root)
    publish_checks.run_and_record(root)
    return pid, root


def test_binding_check_returns_fix_handles(manager):
    pid, root = gated_project(manager)
    check = publish_service.package_binding_check(manager, pid)
    assert check["blocking"] == 0
    assert check["objects"] == 2 and check["bound_objects"] == 1
    [issue] = check["issues"]
    assert issue["object"] == "客户" and issue["path"] == "ontology/object/客户.md"
    assert issue["revision"] and issue["candidates"][0]["table"] == "T_CUSTOMER"
    assert check["tables"] == ["T_CUSTOMER", "T_ORDER"] and check["table_count"] == 2
    assert check["table_resources"] == ["resource/others/附表.csv"]
    assert check["truncated"] is False and check["last_publish"] is None


def test_independent_release_freezes_export_mode_and_ignores_missing_physical_table(manager, tmp_path, monkeypatch):
    from app.services import hub_packages, knowledge_hub

    pid, root = gated_project(manager)
    value, digest = knowledge_hub.source_state(manager, pid, False)
    assert digest == knowledge_hub.source_state(manager, pid, True, binding={'problems': ['unbound']})[1]
    assert value['independent_mapping'] and not value['binding']['objects']
    dest = tmp_path / 'independent.zip'
    record = _publish(manager, pid, dest, request_id='independent_demo')
    assert not record['degraded'] and not record['unbound_objects']
    with zipfile.ZipFile(dest) as archive:
        assert not any(name.endswith('object-data-mappings.json') for name in archive.namelist())
        doc = next(name for name in archive.namelist() if name.endswith('objects/客户.md'))
        assert 'source_intent:' in archive.read(doc).decode()
    task = knowledge_hub.load(hub_packages.directory(pid, 'scope_a') / 'requests/independent_demo/task.json')
    assert task['independent_mapping'] and task['payload']['input_digest'] == digest
    retry = tmp_path / 'retry.zip'
    hub_packages.render(manager, pid, root, task, record['version'], retry, record['ontology_id'])
    with zipfile.ZipFile(retry) as archive:
        assert 'source_intent:' in archive.read(doc).decode()


def test_degrade_argument_never_reactivates_old_writes(manager, tmp_path):
    pid, _ = gated_project(manager)
    dest = tmp_path / 'package.zip'
    result = _publish(manager, pid, dest, allow_unbound=True)
    assert not result['degraded'] and not result['unbound_objects']
    with zipfile.ZipFile(dest) as archive:
        assert not any(name.endswith('object-data-mappings.json') for name in archive.namelist())


def test_degraded_publish_still_enforces_script_contract(manager, tmp_path):
    """逃生通道只放过数据绑定，脚本契约等其他发布检查照常阻断。"""
    pid, root = gated_project(manager)
    (root / "ontology" / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "ontology" / "scripts" / "calc.py").write_text(
        '"""\n关联operation：无\n输入参数：\n    order_id    string    订单号，必填\n"""\n'
        "import argparse\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--other-id', required=True)\n",
        encoding="utf-8",
    )
    commit_all(root)
    # 模拟规则检查已完成，从而验证发布阶段的脚本契约门禁（规则检查对脚本文档也会报参数不一致，先记录检查或确认报错来自契约校验）
    publish_checks.save_record(root, publish_checks.current_content_revision(root), {'passed': True, 'errors': [], 'warnings': [], 'static_checks': {'critical': 0, 'warning': 0, 'info': 0, 'checker_version': publish_checks.checker_version()}})
    with pytest.raises(WorkspaceError, match="契约无效"):
        _publish(manager, pid, tmp_path / "pkg.zip", allow_unbound=True)
    assert manager.get_project(pid).get("last_package_publish") is None


def test_publish_without_any_table_is_not_degraded(manager, tmp_path):
    pid = manager.create_project("纯概念")["id"]
    write_object(manager.project_root(pid), "订单", "T_ORDER", ["ORDER_ID"])
    complete_publish_stages(manager.project_root(pid), commit=False)
    commit_all(manager.project_root(pid))
    publish_checks.run_and_record(manager.project_root(pid))
    _publish(manager, pid, tmp_path / "pkg.zip")
    audit = manager.get_project(pid)["last_package_publish"]
    assert audit["degraded"] is False and audit["unbound_count"] == 0


def test_set_object_data_source_fixes_the_gate(manager, tmp_path):
    pid, root = gated_project(manager)
    issue = publish_service.package_binding_check(manager, pid)["issues"][0]
    publish_service.set_object_data_source(manager, pid, "客户", "t_customer", base_revision=issue["revision"], author="alice")
    assert "# 数据来源\nT_CUSTOMER\n" in (root / "ontology" / "object" / "客户.md").read_text(encoding="utf-8")
    assert publish_service.package_binding_check(manager, pid)["blocking"] == 0
    _publish(manager, pid, tmp_path / "pkg.zip")
    assert manager.get_project(pid)["last_package_publish"]["degraded"] is False


def test_set_object_data_source_guards(manager):
    pid, root = gated_project(manager)
    with pytest.raises(WorkspaceError) as stale:
        publish_service.set_object_data_source(manager, pid, "客户", "", base_revision="stale")
    assert stale.value.status == 409
    with pytest.raises(WorkspaceError, match="不在 schema 资料里"):
        publish_service.set_object_data_source(manager, pid, "客户", "T_UNKNOWN")
    for key in ("不存在", "../客户", ""):
        with pytest.raises(WorkspaceError) as missing:
            publish_service.set_object_data_source(manager, pid, key, "")
        assert missing.value.status == 404
    publish_service.set_object_data_source(manager, pid, "客户", "")
    assert "# 数据来源\n无\n" in (root / "ontology" / "object" / "客户.md").read_text(encoding="utf-8")
