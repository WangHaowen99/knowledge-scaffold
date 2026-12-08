from onto_hub.registry.diff import diff, entry_note
from onto_hub.registry.package import parse_package


def test_demo_diff_names_the_changed_fields(demo_zip):
    old, new = parse_package(demo_zip("1.2.0")), parse_package(demo_zip("1.3.0"))
    result = diff(old, new)
    assert result["total"] == 5
    by_key = {c["key"]: c for c in result["changes"]}
    assert by_key["失水率超限上报"] == {"op": "modify", "type": "rule", "key": "失水率超限上报",
                                  "title": "失水率超限上报", "summary": "阈值 1.5% → 1%"}
    assert by_key["补水泵"]["summary"] == "别名 + 补水装置"
    assert [c["key"] for c in result["changes"] if c["op"] == "add"] == ["管网泄漏处置", "分段关阀", "定压点低压报警"]
    assert result["changes"][0]["summary"] == "新增操作"


def test_reverse_diff_reports_removals(demo_zip):
    old, new = parse_package(demo_zip("1.3.0")), parse_package(demo_zip("1.2.0"))
    result = diff(old, new)
    removed = {c["key"] for c in result["changes"] if c["op"] == "remove"}
    assert removed == {"管网泄漏处置", "分段关阀", "定压点低压报警"}
    assert next(c for c in result["changes"] if c["key"] == "补水泵")["summary"] == "别名 − 补水装置"
    assert diff(old, old)["total"] == 0
    assert diff(old, new, limit=2)["total"] == 5 and len(diff(old, new, limit=2)["changes"]) == 2


def test_entry_history_notes(demo_zip):
    old, new = parse_package(demo_zip("1.2.0")), parse_package(demo_zip("1.3.0"))
    assert entry_note(None, old, "rule:失水率超限上报") == "引入"
    assert entry_note(old, new, "rule:失水率超限上报") == "阈值 1.5% → 1%"
    assert entry_note(old, new, "object:一次网") is None
    assert entry_note(new, old, "rule:定压点低压报警") == "删除"
