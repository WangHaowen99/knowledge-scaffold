"""Report-source regression cases. All documents and paths are synthetic."""

import importlib
from pathlib import Path

import pytest

from app import config


@pytest.fixture
def checker(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(config.ASSETS_DIR) / "workspace-toolkit/scripts"))
    return importlib.import_module("ontology_checker")


@pytest.mark.parametrize("body,expected", [
    ("# 候选\n- **合成规则**：摘要\n", True),
    ("# 详细信息\n## 合成规则\n完整说明。\n", False),
    ("# 详细信息\n###### 合成规则 ###\n完整说明。\n", False),
    ("# 详细信息\n```md\n## 合成规则\n```\n", True),
    ("# 详细信息\n~~~md\n## 合成规则\n~~~\n", True),
    ("# 详细信息\n## 合成规则附录\n说明。\n", True),
    ("# 详细信息\n## 合成规则\n说明。\n## 合成规则\n重复。\n", True),
])
@pytest.mark.parametrize("style", ["code", "markdown"])
def test_report_source_requires_one_real_heading(tmp_path, checker, body, expected, style):
    source = tmp_path / "research" / "synthetic.md"
    source.parent.mkdir()
    source.write_text(body, encoding="utf-8")
    ref = "`research/synthetic.md#合成规则`" if style == "code" else "[来源](research/synthetic.md#合成规则)"
    path = tmp_path / "ontology" / "rule" / "rule_demo.md"
    path.parent.mkdir(parents=True)
    path.write_text("# 规则描述\n合成规则。\n# 适用对象\n无\n# 约束表达\n合成条件。\n# 来源\n" + ref + "\n", encoding="utf-8")
    issues = checker.run_checks(tmp_path / "ontology", tables={})
    found = [issue for issue in issues if issue.category == "来源小节失效"]
    assert bool(found) is expected
    if expected:
        assert found[0].severity == "错误"


def test_external_path_is_rejected_without_reading(tmp_path, checker):
    doc = checker.OntologyDoc(tmp_path / "ontology/rule/rule_demo.md", "rule",
                              "# 来源\n`research/../../outside.md#合成规则`\n")
    issues = checker.check_report_source_anchors(doc, tmp_path)
    assert len(issues) == 1 and "超出" in issues[0].message


def test_package_without_research_keeps_existing_source_resolution(tmp_path, checker):
    doc = checker.OntologyDoc(tmp_path / "ontology/rule/rule_demo.md", "rule",
                              "# 来源\n`research/upstream.md#合成规则`\n")
    assert checker.check_report_source_anchors(doc, tmp_path) == []
