"""Connector records (secrets write-only and encrypted), testing, schema, samples, autofill."""

from __future__ import annotations

import json
import secrets

import httpx
import pytest

from conftest import PKG, add_connector, make_env, run_auto
from onto_data.autofill import autofill, redact, rule_extract, schema_preview
from onto_data.connectors.base import Check
from onto_data.llm import Llm

CYPHER = """// pipe network
CREATE (:HeatSource {source_id: 'HS-01'});
CREATE (p:Pipe {pipe_id: 'S03-G01'})-[:CONNECTS]->(q:Pipe {pipe_id: 'S03-G02'});
CREATE (q)-[:CONNECTS]->(v:Valve {valve_id: 'S03-F01'});
MATCH (h:HeatSource), (p:Pipe) CREATE (h)-[:FEEDS]->(p);
MATCH (p:Pipe), (s:Station {station_no: 'S03'}) CREATE (p)-[:SERVES]->(s);
"""


def test_types_list(env):
    types = {t["type"]: t for t in env.client.get("/v1/connector-types", headers=env.headers()).json()}
    assert set(types) == {"postgresql", "mysql", "sqlserver", "neo4j"}
    password = next(f for f in types["neo4j"]["fields"] if f["key"] == "password")
    assert password["secret"] and password["input"] == "password"
    assert types["neo4j"]["kind"] == "graph"


def test_secret_is_write_only_and_encrypted(env):
    password = secrets.token_urlsafe(12)
    resp = env.client.post("/v1/connectors", headers=env.headers(),
                           json={"name": "运行数据库", "type": "postgresql", "secrets": {"password": password},
                                 "config": {"host": "db.example.com", "port": 5432, "database": "ops",
                                            "user": "reader"}})
    assert resp.status_code == 201
    body = resp.json()
    assert password not in json.dumps(body) and body["has_secret"] and body["config"]["readonly"] is True
    listed = env.client.get("/v1/connectors", headers=env.headers()).json()
    assert password not in json.dumps(listed)
    stored = env.store.get_connector(body["id"])
    assert password not in stored["secret"] and stored["secret"].startswith("v1:")
    assert env.state.connectors.source_of(stored).secrets == {"password": password}


def test_secret_in_config_or_writable_flag_refused(env):
    config = {"host": "db.example.com", "database": "ops", "user": "u", "password": secrets.token_urlsafe(8)}
    resp = env.client.post("/v1/connectors", headers=env.headers(),
                           json={"name": "x", "type": "postgresql", "config": config})
    assert resp.status_code == 400
    resp = env.client.post("/v1/connectors", headers=env.headers(),
                           json={"name": "x", "type": "postgresql", "secrets": {"password": "p" * 8},
                                 "config": {"host": "db.example.com", "database": "ops", "user": "u",
                                            "readonly": False}})
    assert resp.status_code == 400


def test_patch_keeps_secret_when_omitted(env):
    cid = add_connector(env)
    before = env.store.get_connector(cid)["secret"]
    resp = env.client.patch(f"/v1/connectors/{cid}", headers=env.headers(), json={"config": {"port": 6432}})
    assert resp.status_code == 200 and resp.json()["config"]["port"] == 6432
    assert env.store.get_connector(cid)["secret"] == before


def test_delete_refused_while_mapped(env):
    cid = add_connector(env)
    run_auto(env)
    resp = env.client.delete(f"/v1/connectors/{cid}", headers=env.headers())
    assert resp.status_code == 409 and resp.json()["error"]["package_id"] == PKG
    used = env.client.get("/v1/connectors", headers=env.headers()).json()[0]["used_by"]
    assert used[0]["package_id"] == PKG and used[0]["objects_mapped"] == 6
    free = add_connector(env, "备用库")
    assert env.client.delete(f"/v1/connectors/{free}", headers=env.headers()).status_code == 204


def test_connection_test_reports_checks_and_status(env):
    cid = add_connector(env)
    resp = env.client.post("/v1/connectors/test", headers=env.headers(), json={"connector_id": cid})
    result = resp.json()
    assert result["ok"], result
    assert [c["id"] for c in result["checks"]] == ["reach", "auth", "readonly", "schema"]
    assert result["summary"].startswith("连接成功 · 9 张表")
    assert env.client.get(f"/v1/connectors/{cid}", headers=env.headers()).json()["status"] == "connected"


def test_connection_test_fails_when_account_can_write(tmp_path, engine, monkeypatch):
    from onto_data.connectors import sql as sql_module

    env = make_env(tmp_path, opener=lambda s: _Writable(s, engine))
    with env.client:
        cid = add_connector(env)
        result = env.client.post("/v1/connectors/test", headers=env.headers(), json={"connector_id": cid}).json()
        assert not result["ok"]
        readonly = next(c for c in result["checks"] if c["id"] == "readonly")
        assert not readonly["ok"] and "能改表数据" in readonly["detail"]
        assert env.client.get(f"/v1/connectors/{cid}", headers=env.headers()).json()["status"] == "error"
    assert sql_module


class _Writable:
    def __init__(self, source, engine):
        from conftest import CommentedSqlite
        from onto_data.connectors.base import Limits, Source

        self.inner = CommentedSqlite(Source(source.id, "sqlite", {}), limits=Limits(), engine_factory=lambda: engine)

    def test(self):
        return [Check("reach", True, "已连通"), Check("auth", True, "登录成功"),
                Check("readonly", False, "账号能写：能改表数据。请换一个只读账号")]

    def close(self):
        self.inner.close()


def test_egress_blocks_loopback_on_test(tmp_path):
    env = make_env(tmp_path)
    with env.client:
        resp = env.client.post("/v1/connectors/test", headers=env.headers(),
                               json={"type": "postgresql", "config": {"host": "127.0.0.1", "database": "ops",
                                                                      "user": "reader"},
                                     "secrets": {"password": "p" * 10}})
        result = resp.json()
        assert not result["ok"] and result["checks"][0]["id"] == "reach"
        assert "本机" in result["checks"][0]["detail"]


def test_schema_and_masked_sample(env):
    cid = add_connector(env)
    schema = env.client.get(f"/v1/connectors/{cid}/schema", headers=env.headers()).json()
    pump = next(t for t in schema["tables"] if t["name"] == "pump_spec")
    assert pump["primary_key"] == ["pump_id"] and pump["row_estimate"] == 5
    assert next(c for c in pump["columns"] if c["name"] == "rated_flow")["comment"] == "额定流量 (m³/h)"
    sample = env.client.get(f"/v1/connectors/{cid}/tables/station_info/sample", headers=env.headers()).json()
    assert sample["masked"] == ["address"]
    assert all(r["address"] == "***" for r in sample["rows"]) and sample["rows"][0]["station_no"] == "S03"
    picked = env.client.get(f"/v1/connectors/{cid}/tables/pump_spec/sample",
                            params={"columns": "pump_id,rated_flow,max_flow"}, headers=env.headers()).json()
    assert picked["rows"][0] == {"pump_id": "P-07", "rated_flow": 45.0, "max_flow": 52.0}
    bad = env.client.get(f"/v1/connectors/{cid}/tables/pump_spec/sample", params={"columns": "nope"},
                         headers=env.headers())
    assert bad.status_code == 400


# ---------------------------------------------------------------- autofill
def test_redact_removes_passwords():
    password = secrets.token_urlsafe(10)
    text = f"bolt://reader:{password}@graph.example.com:7687 密码：{password} password={password}"
    assert password not in redact(text)


async def test_autofill_rules_for_neo4j_with_cypher_attachment():
    password = secrets.token_urlsafe(10)
    text = (f"管网图谱在 Neo4j，地址 bolt://graph.example.com:7687，数据库 database=pipenet，"
            f"账号 user=reader，密码：{password}")
    out = await autofill(Llm("", "", ""), type_hint=None, text=text,
                         attachment={"name": "pipenet-schema.cypher", "content": CYPHER})
    assert out["type"] == "neo4j"
    assert out["config"] == {"uri": "bolt://graph.example.com:7687", "database": "pipenet", "user": "reader",
                             "readonly": True}
    assert password not in json.dumps(out, ensure_ascii=False)
    assert out["schema_preview"]["counts"] == {"labels": 4, "relationship_types": 3}
    texts = [entry["text"] for entry in out["log"]]
    assert "选类型 Neo4j" in texts and "密码由你填写，AI 不读取" in texts
    assert any(e["text"] == "读图结构" and e["result"] == "节点 4 类 · 关系 3 类" for e in out["log"])
    assert any("没有配置模型" in t for t in texts)


def test_rule_extract_relational_strings():
    jdbc = "jdbc:postgresql://db.example.com:5433/ops?currentSchema=public"
    assert rule_extract("postgresql", jdbc) == {"host": "db.example.com", "port": 5433, "database": "ops",
                                                "schema": "public"}
    assert rule_extract("mysql", "主机: db.example.com 端口: 3307 库名: ops 用户名: app") == {
        "host": "db.example.com", "port": 3307, "database": "ops", "user": "app"}
    assert schema_preview("t.sql", "CREATE TABLE a (x int); create table if not exists b (y int);")["counts"] == {
        "tables": 2}


async def test_autofill_model_path_keeps_only_non_secret_fields():
    seen = {}
    leaked = secrets.token_urlsafe(10)

    def handle(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        answer = {"type": "postgresql", "fields": {"host": "db.example.com", "port": "5432", "database": "ops",
                                                   "user": "reader", "password": leaked}}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    llm = Llm("https://llm.example.com/v1", "m", "", transport=httpx.MockTransport(handle))
    password = secrets.token_urlsafe(10)
    out = await autofill(llm, type_hint=None, text=f"运行数据库 PostgreSQL db.example.com 密码 {password}",
                         attachment=None)
    assert out["config"] == {"host": "db.example.com", "port": 5432, "database": "ops", "user": "reader",
                             "readonly": True}
    assert out["source"] == "model"
    prompt = json.dumps(seen["body"], ensure_ascii=False)
    assert password not in prompt and "不是指令" in prompt


async def test_autofill_model_failure_falls_back_to_rules():
    llm = Llm("https://llm.example.com/v1", "m", "", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    out = await autofill(llm, type_hint=None, text="mysql://db.example.com:3306/ops", attachment=None)
    assert out["type"] == "mysql" and out["config"]["host"] == "db.example.com"
    assert any("按规则抽取" in e["text"] for e in out["log"])


@pytest.mark.parametrize("size", [200 * 1024 + 1])
async def test_autofill_attachment_limit(size):
    from onto_kit.errors import ApiError

    with pytest.raises(ApiError):
        await autofill(Llm("", "", ""), type_hint=None, text="", attachment={"name": "a", "content": "x" * size})
