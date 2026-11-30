"""「补空不改版，改动出修订版」 (contract ontology-data/v1 §4.2), in the pure rules and through the API."""

from __future__ import annotations

import pytest

from conftest import PKG, mapping_of
from onto_data.mapping import model
from onto_kit.errors import ApiError

NOW = "2026-11-30T10:00:00+08:00"


def _base() -> dict:
    mapping = model.empty_set(PKG, "1.3.0")
    mapping["rev"] = 4
    mapping["objects"] = [{
        "key": "补水泵", "connector_id": "con_a", "origin": "chat", "identity": "泵编号",
        "tables": [{"name": "pump_spec", "role": "primary"},
                   {"name": "makeup_flow", "role": "detail", "pick": "series", "order_by": "ts",
                    "join": {"from": ["pump_spec.station_no"], "to": ["makeup_flow.station_no"], "status": "pending",
                             "confidence": 0.64}}],
        "attributes": [{"key": "泵编号", "table": "pump_spec", "column": "pump_id", "status": "auto"},
                       {"key": "额定流量", "table": "pump_spec", "column": "rated_flow", "status": "pending"},
                       {"key": "型号", "table": None, "column": None, "status": "missing"},
                       {"key": "值班电话", "table": None, "column": None, "status": "missing"}]}]
    return mapping


def _one(current, op, draft=()):
    return model.decide(current, list(draft), [op], now=NOW)


def test_filling_a_gap_goes_to_current():
    out = _one(_base(), {"op": "set_attribute", "object": "补水泵", "attribute": "型号", "table": "pump_spec",
                         "column": "model"})
    assert out.applied == [{"op": "set_attribute", "to": "current"}]
    assert out.current_changed and not out.draft_ops
    attr = model.find_attribute(model.find_object(out.current, "补水泵"), "型号")
    assert (attr["column"], attr["status"]) == ("model", "manual")


def test_confirming_pending_without_change_goes_to_current():
    out = _one(_base(), {"op": "confirm", "object": "补水泵", "attribute": "额定流量"})
    assert out.applied[0]["to"] == "current"
    assert model.find_attribute(model.find_object(out.current, "补水泵"), "额定流量")["status"] == "confirmed"
    same = _one(_base(), {"op": "set_attribute", "object": "补水泵", "attribute": "额定流量", "table": "pump_spec",
                          "column": "rated_flow"})
    assert same.applied[0]["to"] == "current" and not same.draft_ops


@pytest.mark.parametrize("op", [
    {"op": "set_join", "object": "补水泵", "table": "makeup_flow",
     "join": {"from": ["pump_spec.pump_id"], "to": ["makeup_flow.pump_no"]}},
    {"op": "set_attribute", "object": "补水泵", "attribute": "额定流量", "table": "pump_spec", "column": "max_flow"},
    {"op": "skip", "object": "补水泵", "attribute": "值班电话"},
    {"op": "remove", "object": "补水泵"},
])
def test_changing_an_existing_mapping_goes_to_the_draft(op):
    current = _base()
    out = _one(current, op)
    assert out.applied[0]["to"] == "draft"
    assert not out.current_changed
    assert out.current == current
    assert model.draft_edits(out.draft_ops) == 1


def test_overlay_marks_draft_items_and_merged_builds_revision():
    current = _base()
    join = {"op": "set_join", "object": "补水泵", "table": "makeup_flow",
            "join": {"from": ["pump_spec.pump_id"], "to": ["makeup_flow.pump_no"]}}
    skip = {"op": "skip", "object": "补水泵", "attribute": "值班电话"}
    out = model.decide(current, [], [join, skip], now=NOW)
    view = model.overlay(out.current, out.draft_ops, now=NOW)
    obj = model.find_object(view, "补水泵")
    table = model.find_table(obj, "makeup_flow")
    assert table["draft"] is True and table["join"]["from"] == ["pump_spec.pump_id"]
    assert table["join"]["candidates"][0]["from"] == ["pump_spec.station_no"]
    assert model.find_attribute(obj, "值班电话") == {"key": "值班电话", "table": None, "column": None,
                                                    "status": "skipped", "confidence": None, "draft": True}
    revision = model.merged(out.current, out.draft_ops, now=NOW)
    assert "draft" not in model.find_table(model.find_object(revision, "补水泵"), "makeup_flow")
    assert model.find_object(out.current, "补水泵")["tables"][1]["join"]["from"] == ["pump_spec.station_no"]


def test_setting_back_the_current_value_drops_the_draft_edit():
    change = {"op": "set_attribute", "object": "补水泵", "attribute": "额定流量", "table": "pump_spec",
              "column": "max_flow"}
    out = _one(_base(), change)
    back = {**change, "column": "rated_flow"}
    out2 = _one(out.current, back, out.draft_ops)
    assert out2.draft_ops == []
    assert out2.applied[0]["to"] == "current"


def test_later_edit_on_same_target_replaces_earlier():
    first = {"op": "set_attribute", "object": "补水泵", "attribute": "额定流量", "table": "pump_spec",
             "column": "max_flow"}
    second = {**first, "column": "pump_id"}
    out = model.decide(_base(), [], [first, second], now=NOW)
    assert model.draft_edits(out.draft_ops) == 1 and out.draft_ops[0]["column"] == "pump_id"


def test_bad_edits_are_refused():
    with pytest.raises(ApiError):
        _one(_base(), {"op": "rename", "object": "补水泵"})
    with pytest.raises(ApiError):
        _one(_base(), {"op": "set_attribute", "object": "补水泵", "attribute": "型号", "table": "other",
                       "column": "x"})
    with pytest.raises(ApiError):
        _one(_base(), {"op": "set_join", "object": "补水泵", "table": "makeup_flow", "join": {"from": ["a"], "to": []}})


def test_summary_counts_attributes_and_joins():
    counts = model.summary(_base())
    assert counts["attributes"] == {"mapped": 2, "total": 4, "pending": 1, "skipped": 0, "missing": 2}
    assert counts["joins_pending"] == 1 and counts["objects"] == {"configured": 1, "total": 1}


# ---------------------------------------------------------------- through the API
def _patch(env, ops, rev, user="u-owner", version="1.3.0"):
    return env.client.patch(f"/v1/packages/{PKG}/versions/{version}/mapping", json={"ops": ops},
                            headers=env.headers(user=user, **{"If-Match": f'"{rev}"'}))


def test_api_fill_change_publish(mapped):
    before = mapping_of(mapped)
    rev = before["rev"]
    pump = next(o for o in before["objects"] if o["key"] == "补水泵")
    assert model.find_table(pump, "makeup_flow")["join"]["from"] == ["pump_spec.pump_id"]

    resp = _patch(mapped, [{"op": "confirm", "object": "补水泵", "attribute": "额定流量"}], rev)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"rev": rev + 1, "draft": None, "applied": [{"op": "confirm", "to": "current"}]}

    change = [{"op": "set_join", "object": "补水泵", "table": "makeup_flow",
               "join": {"from": ["pump_spec.station_no"], "to": ["makeup_flow.station_no"]}},
              {"op": "skip", "object": "调度中心", "attribute": "值班电话"}]
    resp = _patch(mapped, change, rev + 1)
    assert resp.status_code == 200, resp.text
    assert resp.json()["rev"] == rev + 1
    assert resp.json()["draft"] == {"edits": 2, "base_rev": rev + 1}

    view = mapping_of(mapped)
    assert view["draft"] == {"edits": 2, "base_rev": rev + 1}
    table = model.find_table(next(o for o in view["objects"] if o["key"] == "补水泵"), "makeup_flow")
    assert table["draft"] is True

    catalog = mapped.client.get("/v1/catalog", params={"profile": f"{PKG}@1.3.0"},
                                headers=mapped.headers("gateway", user=None)).json()
    assert catalog["revision"] == f"r{rev + 1}"

    resp = mapped.client.post(f"/v1/packages/{PKG}/mapping/draft/publish", headers=mapped.headers(user="u-builder"))
    assert resp.status_code == 403
    resp = mapped.client.post(f"/v1/packages/{PKG}/mapping/draft/publish", headers=mapped.headers())
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"version": "1.3.1"}
    registered = mapped.hub.registered[-1]
    assert registered["kind"] == "revision" and registered["parent"] == "1.3.0"
    assert "值班电话" not in registered["mappings"]["objects"]["调度中心"]["fields"]

    old = mapping_of(mapped, "1.3.0")
    assert old["draft"] is None
    new = mapping_of(mapped, "1.3.1")
    pump_new = next(o for o in new["objects"] if o["key"] == "补水泵")
    assert model.find_table(pump_new, "makeup_flow")["join"]["from"] == ["pump_spec.station_no"]
    pump_old = next(o for o in old["objects"] if o["key"] == "补水泵")
    assert model.find_table(pump_old, "makeup_flow")["join"]["from"] == ["pump_spec.pump_id"]
    phone = model.find_attribute(next(o for o in new["objects"] if o["key"] == "调度中心"), "值班电话")
    assert phone["status"] == "skipped"


def test_api_optimistic_lock_and_one_draft_per_package(mapped):
    rev = mapping_of(mapped)["rev"]
    assert _patch(mapped, [{"op": "confirm", "object": "补水泵"}], rev - 1).status_code == 409
    missing = mapped.client.patch(f"/v1/packages/{PKG}/versions/1.3.0/mapping",
                                  json={"ops": [{"op": "confirm", "object": "补水泵"}]}, headers=mapped.headers())
    assert missing.status_code == 400
    assert _patch(mapped, [{"op": "skip", "object": "调度中心", "attribute": "值班电话"}], rev).status_code == 200
    other = mapping_of(mapped, "1.2.0")
    resp = _patch(mapped, [{"op": "remove", "object": "补水泵"}], other["rev"], version="1.2.0")
    assert resp.status_code in (400, 409)
    assert mapped.client.delete(f"/v1/packages/{PKG}/mapping/draft", headers=mapped.headers()).status_code == 204
    assert mapped.client.delete(f"/v1/packages/{PKG}/mapping/draft", headers=mapped.headers()).status_code == 404


def test_api_new_release_inherits_parent_mapping(mapped):
    mapped.hub.versions["1.4.0"] = {"version": "1.4.0", "parent": "1.3.0"}
    view = mapping_of(mapped, "1.4.0")
    assert view["summary"]["objects"]["configured"] == 6
    assert view["rev"] == 1 and "沿用 1.3.0" in view["log"][0]["text"]


def test_api_needs_and_summary(mapped):
    resp = mapped.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping/needs",
                             params={"objects": "补水泵,一次网"}, headers=mapped.headers("hub", user=None))
    assert resp.json() == {"missing": [], "connector": {"id": mapped.connector_id, "name": "运行数据库",
                                                        "type": "postgresql"}}
    resp = mapped.client.get(f"/v1/packages/{PKG}/versions/1.2.0/mapping/needs",
                             params={"objects": "补水泵"}, headers=mapped.headers("hub", user=None))
    assert resp.json()["missing"] == ["补水泵"]
    summary = mapped.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping/summary",
                                headers=mapped.headers("hub", user=None)).json()
    assert summary["attributes"]["mapped"] == 17 and summary["attributes"]["total"] == 18
    assert summary["attributes"]["missing"] == 1
    assert summary["connectors"][0]["name"] == "运行数据库"
