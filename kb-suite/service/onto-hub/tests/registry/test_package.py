import io
import zipfile

import pytest

from onto_hub.registry.package import PackageError, parse_package


def _zip(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return out.getvalue()


def test_demo_package_counts_and_provenance(demo_zip):
    package = parse_package(demo_zip("1.3.0"))
    assert package.root == "heat-station-ops"
    assert package.manifest["id"] == "heat-station-ops"
    assert package.counts() == {"objects": 18, "relations": 24, "operations": 11, "rules": 13, "metrics": 6,
                                "scripts": 7}
    assert package.provenance() == {"with": 50, "total": 55}
    assert not package.problems
    missing = {e.id for e in package.entries if not e.anchors}
    assert {"object:运行班组", "operation:值班交接", "metric:二次网温差"} <= missing


def test_demo_object_frontmatter_fields_relations_and_anchors(demo_zip):
    package = parse_package(demo_zip("1.3.0"))
    pump = package.by_id["object:补水泵"]
    assert pump.aliases == ["补水装置", "定压补水泵"]
    assert pump.summary.startswith("热源厂定压补水系统的水泵")
    assert [a["key"] for a in pump.attributes] == ["泵编号", "型号", "额定流量", "运行状态", "运行频率", "小时补水量"]
    assert pump.attributes[2]["unit"] == "m³/h"
    assert pump.anchors[0] == {"anchor": "file:resource/others/补水泵运行维护手册.pdf#p:3",
                               "quote": "补水泵由定压点压力控制自动启停，额定流量、扬程以铭牌为准。"}
    assert {"source": "object:补水泵", "label": "补水", "target": "object:一次网", "note": "向一次网补充软化水",
            "join": ""} in package.relations


def test_demo_uses_and_scripts(demo_zip):
    package = parse_package(demo_zip("1.3.0"))
    rule = package.by_id["rule:失水率超限上报"]
    assert rule.uses == ["object:一次网", "object:调度中心", "metric:失水率"]
    script = package.by_id["script:calc_loss_rate"]
    assert script.files == ["scripts/calc_loss_rate.py"]
    assert "operation:失水率计算" in script.uses
    assert package.by_path["scripts/calc_loss_rate.py"] is script
    assert "rule:失水率超限上报" in package.referenced_by["object:一次网"]


def test_agent_solution_sample_is_read_tolerantly(sample_zip):
    package = parse_package(sample_zip)
    assert package.manifest["name"] == "通用工程变更案例知识包"
    assert package.root == "synthetic-change-lifecycle"
    change = package.by_id["object:工程变更"]
    assert change.aliases == ["变更通知", "工程变更通知", "变更单"]
    assert change.attributes[0]["key"] == "change_id"
    assert change.attributes[0]["name"] == "变更编号"
    # 「目标对象」 column; targets outside the trimmed copy are reported, not fatal
    assert {"source": "object:工程变更", "label": "defines", "target": "object:变更条目", "note":
            "通过change_id一对多定义通用变更要求。", "join": ""} in package.relations
    assert any("产品变更用料" in p for p in package.problems)
    # rules use ``applies_to.objects``; scripts point at their operation with ``bound_operation``
    assert "object:工程变更" in package.by_id["rule:范围时间与授权"].uses
    assert package.by_id["metric:实际交付延期"].uses == ["object:产品"]
    assert package.counts()["scripts"] == 1


def test_missing_frontmatter_index_and_tables_still_yield_entries():
    data = _zip({
        "objects/阀门.md": ("# 对象描述\n\n管道上的阀门。\n\n# 关联对象\n\n"
                            "- 阀门 → 安装于（管段编号 → 编号）→ [[管段]]\n"),
        "objects/管段.md": ("管段的说明。\n\n# 对象属性清单\n\n"
                            "| 中文名称 | 英文名称 | 类型 |\n|---|---|---|\n| 编号 | no | 文本 |\n"),
        "rules/关阀.md": "关闭 [[阀门]] 前要取得许可。\n\n# 原始资料来源\n\n`resource/others/操作说明.pdf#p:2`\n",
        "scripts/helper.py": '"""辅助函数"""\n',
    })
    package = parse_package(data)
    valve = package.by_id["object:阀门"]
    assert valve.summary == "管道上的阀门。"
    assert package.relations == [{"source": "object:阀门", "label": "安装于", "target": "object:管段", "note": "",
                                  "join": "管段编号 → 编号"}]
    assert package.by_id["object:管段"].attributes[0]["key"] == "no"
    rule = package.by_id["rule:关阀"]
    assert rule.uses == ["object:阀门"]  # from the wiki link when there is no frontmatter
    assert rule.anchors[0]["anchor"] == "file:resource/others/操作说明.pdf#p:2"
    assert package.by_id["script:helper"].summary == "辅助函数"


def test_broken_frontmatter_is_ignored():
    package = parse_package(_zip({"manifest.yaml": "kind: ontology-package\n",
                                  "objects/x.md": "---\nkey: [unclosed\n---\n# 对象描述\n\n一个对象。\n"}))
    entry = package.by_id["object:x"]
    assert entry.title == "x"
    assert entry.summary == "一个对象。"


@pytest.mark.parametrize("files", [{"../evil.md": "x"}, {"/abs/objects/a.md": "x"}])
def test_unsafe_paths_are_refused(files):
    with pytest.raises(PackageError):
        parse_package(_zip(files))


def test_not_a_zip_or_empty_is_refused():
    with pytest.raises(PackageError):
        parse_package(b"not a zip")
    with pytest.raises(PackageError):
        parse_package(_zip({"readme.txt": "hello"}))
