"""工作台对照提示回归，输入全部为合成数据。"""

from pathlib import Path

import pytest

from app.services import schema_reconcile


@pytest.mark.parametrize("counts", [{"mismatch": 2}, {}, {"mismatch": True}])
@pytest.mark.parametrize("required_done", [False, True])
def test_mismatches_are_reported_by_category(monkeypatch, counts, required_done):
    result = {
        "counts": counts,
        "items": [
            {"id": "synthetic:1", "category": "mismatch", "reason": "primary_key"},
            {"id": "synthetic:2", "category": "mismatch", "reason": "shared_table"},
        ],
    }
    monkeypatch.setattr(schema_reconcile, "read_result", lambda root: result)
    assert schema_reconcile.notices(Path("."), required_done=required_done) == [{
        "kind": "reconcile_mismatch", "count": 2, "text": "2 项对不上",
        "actions": [{"label": "查看", "type": "dialog", "dialog": "schema_reconcile", "tab": "mismatch"}],
    }]


def test_notice_counts_change_and_clear_with_the_report(monkeypatch):
    result = {"items": [
        {"id": "synthetic:1", "category": "mismatch", "reason": "type"},
        {"id": "synthetic:2", "category": "table_extra", "reason": "pending"},
        {"id": "synthetic:3", "category": "ontology_extra", "reason": "missing_data"},
    ]}
    monkeypatch.setattr(schema_reconcile, "read_result", lambda root: result)
    notices = schema_reconcile.notices(Path("."), required_done=False)
    assert [(notice["kind"], notice["count"]) for notice in notices] == [
        ("missing_data", 1), ("reconcile_pending", 1), ("reconcile_mismatch", 1),
    ]
    result["items"] = []
    assert schema_reconcile.notices(Path("."), required_done=True) == []
    monkeypatch.setattr(schema_reconcile, "read_result", lambda root: None)
    assert schema_reconcile.notices(Path("."), required_done=True) == []


def test_validation_notice_links_to_an_unresolved_report_and_clears_after_handling(tmp_path):
    from app.services.flow.view import _validation_notices

    folder = tmp_path / "reports"
    folder.mkdir()
    report = folder / "synthetic.md"
    report.write_text("# Synthetic check\n- [ ] Synthetic unresolved issue\n", encoding="utf-8")
    nodes = [{"id": "core.validate", "state": "ready"}]
    notices = _validation_notices(tmp_path, nodes)
    assert notices[0]["count"] == 1 and "校验尚未完成" in notices[0]["text"]
    assert notices[0]["actions"][0]["params"] == {"report": "synthetic"}
    report.write_text("# Synthetic check\n- [x] Synthetic resolved issue\n", encoding="utf-8")
    assert _validation_notices(tmp_path, nodes) == []
