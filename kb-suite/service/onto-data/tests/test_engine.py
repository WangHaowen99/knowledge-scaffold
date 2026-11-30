"""The mapping engine: scores, the 「拿不准」 rules, measured join keys and trial queries."""

from __future__ import annotations

import copy

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from conftest import OBJECTS, PKG, CommentedSqlite, mapping_of
from onto_data.connectors.base import Limits, Source
from onto_data.mapping import engine, rules
from onto_data.mapping.joins import Measure, SqlProber, measure
from onto_data.mapping.similarity import key_name_sim, text_sim


def _defn(key: str) -> dict:
    return {"key": key, "title": key, "aliases": [], "summary": "", "attributes": OBJECTS[key]["attributes"],
            "relations": []}


def _tables(sql_conn) -> list[engine.Table]:
    return engine.tables_of(sql_conn.schema(), "sqlite")


def test_text_similarity_basics():
    assert text_sim("额定流量", "额定流量 (m³/h)") == 1.0
    assert text_sim("额定流量", "最大流量 (m³/h)") < rules.ATTR_CANDIDATE_MIN
    assert text_sim("补水泵", "补水泵规格表") == pytest.approx(0.85)
    assert key_name_sim("pump_spec", "pump_id", "makeup_flow", "pump_no") == 1.0
    assert key_name_sim("customers", "id", "orders", "customer_id") == pytest.approx(0.9)


def test_attribute_scores_prefer_the_commented_column(sql_conn):
    tables = {t.name: t for t in _tables(sql_conn)}
    attr = {"key": "额定流量", "type": "number", "unit": "m³/h"}
    rated = engine.attribute_score(attr, tables["pump_spec"].column("rated_flow"))
    top = engine.attribute_score(attr, tables["pump_spec"].column("max_flow"))
    assert rated.score >= rules.ATTR_AUTO_MIN > top.score
    assert "额定流量" in rated.reason


def test_type_mismatch_lowers_score(sql_conn):
    tables = {t.name: t for t in _tables(sql_conn)}
    number = engine.attribute_score({"key": "型号", "type": "number"}, tables["pump_spec"].column("model"))
    text_ = engine.attribute_score({"key": "型号", "type": "string"}, tables["pump_spec"].column("model"))
    assert number.score < text_.score


def test_object_is_mapped_with_measured_joins(sql_conn):
    result = engine.map_object(_defn("补水泵"), _tables(sql_conn), connector_id="c", prober=SqlProber(sql_conn),
                               origin="ai", now="t")
    obj = result.mapping
    assert obj["identity"] == "泵编号"
    names = [t["name"] for t in obj["tables"]]
    assert names[0] == "pump_spec" and set(names[1:]) == {"pump_status", "makeup_flow"}
    status, flow = (next(t for t in obj["tables"] if t["name"] == n) for n in ("pump_status", "makeup_flow"))
    assert status["pick"] == "latest" and status["order_by"] == "ts"
    assert flow["pick"] == "series"
    # the station-number join fans out (three pumps per station); the pump number join is unique and complete
    assert flow["join"]["from"] == ["pump_spec.pump_id"] and flow["join"]["to"] == ["makeup_flow.pump_no"]
    assert flow["join"]["status"] == "auto"
    alt = flow["join"]["candidates"][0]
    assert alt["from"] == ["pump_spec.station_no"] and alt["confidence"] == pytest.approx(rules.FANOUT_FACTOR, abs=0.01)
    attrs = {a["key"]: a for a in obj["attributes"]}
    assert (attrs["小时补水量"]["table"], attrs["小时补水量"]["column"]) == ("makeup_flow", "hourly_m3")
    assert (attrs["运行状态"]["table"], attrs["运行状态"]["column"]) == ("pump_status", "state")
    assert attrs["泵编号"]["status"] == "auto"


def test_missing_attribute_and_unrelated_tables(sql_conn):
    obj = engine.map_object(_defn("调度中心"), _tables(sql_conn), connector_id="c", prober=SqlProber(sql_conn),
                            origin="ai", now="t").mapping
    assert [t["name"] for t in obj["tables"]] == ["dispatch_center"]
    phone = next(a for a in obj["attributes"] if a["key"] == "值班电话")
    assert phone["status"] == "missing" and phone["table"] is None


def test_no_table_for_an_unknown_object(sql_conn):
    defn = {"key": "冷却塔", "attributes": [{"key": "风机电流", "type": "number"}]}
    result = engine.map_object(defn, _tables(sql_conn), connector_id="c", prober=None, origin="ai", now="t")
    assert result.mapping is None


def test_join_status_rules():
    def cand(score, unique, inclusion, declared=False):
        c = engine.JoinCandidate(["a.x"], ["b.x"], 1.0, declared, Measure(unique, inclusion))
        c.score = score
        return c
    assert engine.join_status([cand(1.0, True, 1.0), cand(0.6, False, 1.0)]) == "auto"
    assert engine.join_status([cand(1.0, False, 1.0)]) == "pending"            # fans out
    assert engine.join_status([cand(0.9, True, 0.9)]) == "pending"             # inclusion below 0.95
    assert engine.join_status([cand(0.9, True, 1.0), cand(0.8, True, 1.0)]) == "pending"   # lead below 0.15
    naming_only = engine.JoinCandidate(["a.x"], ["b.x"], 1.0, False, None)
    naming_only.score = 0.55
    assert engine.join_status([naming_only]) == "pending"
    assert engine.join_status([cand(1.0, True, None, declared=True)]) == "auto"   # declared foreign key


@pytest.fixture
def big_engine():
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE parent (pid TEXT PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE child (id INTEGER PRIMARY KEY, pid TEXT, other TEXT)"))
        for i in range(3000):
            conn.execute(text("INSERT INTO parent VALUES (:p)"), {"p": f"K{i:05d}"})
        for i in range(2990, 3000):
            conn.execute(text("INSERT INTO child (pid, other) VALUES (:p, :o)"), {"p": f"K{i:05d}", "o": f"Z{i}"})
        conn.execute(text("INSERT INTO child (pid, other) VALUES ('K02990', NULL)"))
    return eng


def test_inclusion_is_measured_against_the_whole_other_side(big_engine):
    conn = CommentedSqlite(Source("c", "sqlite", {}), limits=Limits(), engine_factory=lambda: big_engine)
    prober = SqlProber(conn, sample=5)
    # keys at the end of a 3000-row parent are found: the parent side is never limited
    assert prober.inclusion("child", ["pid"], "parent", ["pid"]) == 1.0
    assert prober.inclusion("child", ["other"], "parent", ["pid"]) == 0.0
    assert prober.duplicate_keys("parent", ["pid"]) == 0
    assert prober.duplicate_keys("child", ["pid"]) == 1
    m = measure(prober, one_table="child", one_columns=["pid"], many_table="parent", many_columns=["pid"])
    assert m.one_side_unique is False


def test_failed_probe_leaves_join_unmeasured(sql_conn):
    m = measure(SqlProber(sql_conn), one_table="nope", one_columns=["x"], many_table="pump_spec",
                many_columns=["pump_id"])
    assert m.one_side_unique is None and m.inclusion is None and not m.measured


def test_relations_use_measured_keys(mapped):
    view = mapping_of(mapped)
    rels = {(r["source"], r["label"]): r for r in view["relations"]}
    belongs = rels[("补水泵", "归属")]
    assert belongs["join"] == {"from": ["pump_spec.station_no"], "to": ["station_info.station_no"], "label": "站号"}
    assert belongs["status"] == "auto"
    assert rels[("补水箱", "供水")]["join"]["to"] == ["pump_spec.pump_id"]


# ---------------------------------------------------------------- trial queries
def _trial(env, obj, sample=None, use_draft=False):
    resp = env.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/test", headers=env.headers(),
                           json={"object": obj, "sample": sample or {}, "use_draft": use_draft})
    assert resp.status_code == 200, resp.text
    return resp.json()["results"][0]


def test_trial_passes_with_pump_number_join(mapped):
    result = _trial(mapped, "补水泵", {"filters": {"换热站.站号": "S03"},
                                     "time_range": {"from": "2026-11-29T10:00", "to": "2026-11-29T11:00"}})
    assert result["ok"] and result["row_count"] == 3
    assert {r["泵编号"]: r["小时补水量"] for r in result["rows"]} == {"P-07": 6.2, "P-08": 0.0, "P-09": 6.4}
    assert {c["name"]: c["table"] for c in result["columns"]}["运行状态"] == "pump_status"
    assert result["query_id"].startswith("q_")


def test_trial_detects_fanout_with_station_join(mapped):
    rev = mapping_of(mapped)["rev"]
    resp = mapped.client.patch(
        f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=mapped.headers(**{"If-Match": str(rev)}),
        json={"ops": [{"op": "set_join", "object": "补水泵", "table": "makeup_flow",
                       "join": {"from": ["pump_spec.station_no"], "to": ["makeup_flow.station_no"]}}]})
    assert resp.json()["applied"][0]["to"] == "draft"
    sample = {"filters": {"换热站.站号": "S03"}, "time_range": {"from": "2026-11-29T10:00", "to": "2026-11-29T11:00"}}
    current = _trial(mapped, "补水泵", sample)
    assert current["ok"] and current["row_count"] == 3
    drafted = _trial(mapped, "补水泵", sample, use_draft=True)
    assert not drafted["ok"] and drafted["row_count"] == 9
    fanout = next(p for p in drafted["problems"] if p["kind"] == "fanout")
    assert "3 个补水泵对出 9 行，每个重复 3 次" in fanout["detail"]


def test_trial_reports_empty_and_errors(mapped):
    result = _trial(mapped, "补水泵", {"filters": {"泵编号": "P-99"}})
    assert not result["ok"] and result["problems"][0]["kind"] == "empty"
    result = _trial(mapped, "补水泵", {"filters": {"不存在的属性": "x"}})
    assert result["problems"][0]["kind"] == "error"


def test_trial_type_problem(mapped):
    mapping = copy.deepcopy(mapped.store.get_mapping(PKG, "1.3.0"))
    pump = next(o for o in mapping["objects"] if o["key"] == "补水泵")
    model_attr = next(a for a in pump["attributes"] if a["key"] == "额定流量")
    model_attr["column"] = "model"
    mapping["rev"] += 1
    mapped.store.put_mapping(mapping)
    result = _trial(mapped, "补水泵", {"filters": {"泵编号": "P-07"}})
    assert any(p["kind"] == "type" for p in result["problems"])


# ---------------------------------------------------------------- what the data source page shows
def test_notes_labels_and_unconfigured_objects(env):
    from conftest import add_connector, run_auto

    add_connector(env)
    run_auto(env, objects=["补水泵", "调度中心"])
    view = mapping_of(env)
    objects = {o["key"]: o for o in view["objects"]}
    assert objects["一次网"]["tables"] == [] and objects["一次网"]["configured"] is False
    pump = objects["补水泵"]
    texts = [n["text"] for n in pump["notes"]]
    assert texts[0] == "规格表：泵编号不重复，一个补水泵一行，作主表"
    assert "运行状态表：也有泵编号，值全部对得上" in texts
    flow = next(t for t in pump["tables"] if t["name"] == "makeup_flow")
    assert flow["join"]["label"] == "泵编号" and flow["join"]["candidates"][0]["label"] == "站号"
    phone = [n for n in objects["调度中心"]["notes"] if n["status"] == "warn"]
    assert phone == [{"status": "warn", "text": "值班电话：库里没有对应字段"}]


def test_suggestions_list_bound_and_unbound_connectors(env):
    from conftest import add_connector, run_auto

    relational = add_connector(env)
    run_auto(env, objects=["补水泵"])
    graph = env.client.post("/v1/connectors", headers=env.headers(),
                            json={"name": "管网图谱", "type": "neo4j", "secrets": {"password": "p" * 12},
                                  "config": {"uri": "bolt://graph.example.com:7687", "user": "reader"}}).json()["id"]
    suggestions = {s["connector_id"]: s for s in mapping_of(env)["suggestions"]}
    assert suggestions[relational]["state"] == "bound" and suggestions[relational]["hint"] == "已配 1 个对象"
    assert suggestions[graph]["state"] == "unbound" and suggestions[graph]["type"] == "neo4j"
    assert suggestions[graph]["hint"].endswith("连接关系")


def test_trial_picks_its_own_sample_and_says_what_it_found(mapped):
    resp = mapped.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/test", headers=mapped.headers(),
                              json={"object": "补水泵"})
    body = resp.json()
    assert body["sample_label"] == "3 号站的补水泵" and body["sample_at"] == "2026-11-29 10:00:00"
    result = body["results"][0]
    assert result["summary"] == "3 个补水泵各 1 行，3 张表拼进同一行"
    whole = mapped.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/test", headers=mapped.headers(),
                               json={}).json()
    assert whole["sample_label"] == "3 号站" and len(whole["results"]) == 6
    assert all(r["ok"] for r in whole["results"]), [r["summary"] for r in whole["results"]]


def test_trial_summary_names_the_fanout(mapped):
    rev = mapping_of(mapped)["rev"]
    mapped.client.patch(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=mapped.headers(**{"If-Match": str(rev)}),
                        json={"ops": [{"op": "set_join", "object": "补水泵", "table": "makeup_flow",
                                       "join": {"from": ["pump_spec.station_no"], "to": ["makeup_flow.station_no"]}}]})
    pump = next(o for o in mapping_of(mapped)["objects"] if o["key"] == "补水泵")
    flow = next(t for t in pump["tables"] if t["name"] == "makeup_flow")
    assert flow["join"]["label"] == "站号" and flow["join"]["candidates"][0]["label"] == "泵编号"
    body = mapped.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/test", headers=mapped.headers(),
                              json={"object": "补水泵", "use_draft": True}).json()
    assert body["results"][0]["summary"] == "3 个补水泵对出 9 行，每个重复 3 次"
