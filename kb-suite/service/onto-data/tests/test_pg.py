"""PostgreSQL 16 in Docker with the demo seed (``deploy/compose/onto/demo/db/postgres.sql``).

Run with ``python -m pytest -m pg``. The container is started for this module and removed afterwards;
passwords are generated at run time.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import PKG, make_env, mapping_of, run_auto
from onto_data.connectors.base import ConnectorFailure, Limits, Source
from onto_data.connectors.sql import SqlConnector
from onto_data.egress import EgressPolicy

pytestmark = pytest.mark.pg
SEED = Path(__file__).resolve().parents[3] / "deploy" / "compose" / "onto" / "demo" / "db" / "postgres.sql"
IMAGE = "postgres:16"


DOCKER = shutil.which("docker") or "docker"


def _docker(*args: str) -> str:
    return subprocess.run(  # NOSONAR(S4721) test-only docker CLI, argv list without a shell
        [DOCKER, *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def pg():
    if shutil.which("docker") is None:
        pytest.skip("docker is not available")
    admin, reader = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
    name = "onto-data-test-" + secrets.token_hex(4)
    _docker("run", "--rm", "-d", "--name", name, "-e", f"POSTGRES_PASSWORD={admin}", "-e", "POSTGRES_DB=ops",
            "-e", f"DEMO_DB_READER_PASSWORD={reader}", "-v", f"{SEED}:/docker-entrypoint-initdb.d/postgres.sql:ro",
            "-p", "127.0.0.1::5432", IMAGE)
    try:
        port = int(_docker("port", name, "5432/tcp").splitlines()[0].rsplit(":", 1)[1])
        info = {"port": port, "admin": admin, "reader": reader, "name": name}
        _wait(info)
        yield info
    finally:
        subprocess.run(  # NOSONAR(S4721) test-only docker CLI, argv list without a shell
            [DOCKER, "rm", "-f", name], capture_output=True, check=False)


def _wait(info: dict) -> None:
    deadline = time.time() + 90
    conn = _connector(info, "reader")
    while time.time() < deadline:
        try:
            if conn.run("SELECT COUNT(*) AS n FROM weather_hourly").rows[0]["n"] == 96:
                return
        except ConnectorFailure:
            pass
        conn.close()
        time.sleep(1)
    raise RuntimeError("the demo database did not come up")


def _connector(info: dict, who: str, timeout_s: int = 15) -> SqlConnector:
    user, password = ("reader", info["reader"]) if who == "reader" else ("postgres", info["admin"])
    source = Source("con_pg", "postgresql", {"host": "127.0.0.1", "port": info["port"], "database": "ops",
                                             "user": user}, {"password": password})
    return SqlConnector(source, limits=Limits(statement_timeout_s=timeout_s),
                        policy=EgressPolicy.from_settings("", "127.0.0.1"))


def test_seed_shape_and_readonly_account(pg):
    conn = _connector(pg, "reader")
    schema = conn.schema()
    assert len(schema["tables"]) == 12
    assert sum(len(t["columns"]) for t in schema["tables"]) == 186
    pump = next(t for t in schema["tables"] if t["name"] == "pump_spec")
    assert pump["comment"] == "补水泵规格表"
    comments = {c["name"]: c["comment"] for c in pump["columns"]}
    assert comments["rated_flow"] == "额定流量 (m³/h)" and comments["max_flow"] == "最大流量 (m³/h)"
    checks = {c.id: c for c in conn.test()}
    assert checks["readonly"].ok and checks["schema"].detail == "12 张表 · 186 个字段"
    admin = {c.id: c for c in _connector(pg, "admin").test()}
    assert not admin["readonly"].ok and "超级用户" in admin["readonly"].detail


def test_demo_numbers(pg):
    conn = _connector(pg, "reader")
    rows = conn.run("SELECT pump_id FROM pump_spec WHERE station_no = 'S03' ORDER BY pump_id").rows
    assert [r["pump_id"] for r in rows] == ["P-07", "P-08", "P-09"]
    daily = conn.run("SELECT AVG(s) AS a FROM (SELECT ts, SUM(hourly_m3) AS s FROM makeup_flow WHERE station_no = 'S03'"
                     " AND ts >= '2026-11-29' AND ts < '2026-11-30' GROUP BY ts) x").rows[0]["a"]
    assert round(daily, 1) == 18.6
    circ = conn.run("SELECT AVG(circ_m3h) AS a FROM net_flow WHERE station_no = 'S03' AND ts >= '2026-11-29'"
                    " AND ts < '2026-11-30'").rows[0]["a"]
    assert round(circ) == 1330
    by_station = conn.run("SELECT COUNT(*) AS n FROM pump_spec p JOIN makeup_flow m ON m.station_no = p.station_no"
                          " WHERE p.pump_id = 'P-07' AND m.ts = '2026-11-29 10:00'").rows[0]["n"]
    by_pump = conn.run("SELECT COUNT(*) AS n FROM pump_spec p JOIN makeup_flow m ON m.pump_no = p.pump_id"
                       " WHERE p.pump_id = 'P-07' AND m.ts = '2026-11-29 10:00'").rows[0]["n"]
    assert (by_station, by_pump) == (3, 1)


def test_session_is_read_only_and_statements_time_out(pg):
    conn = _connector(pg, "admin", timeout_s=1)
    with conn.engine().connect() as raw:
        cursor = raw.connection.dbapi_connection.cursor()
        with pytest.raises(Exception, match="read-only"):
            cursor.execute("CREATE TABLE t_write_probe (a int)")
        raw.connection.dbapi_connection.rollback()
    with pytest.raises(ConnectorFailure):
        conn.run("SELECT pg_sleep(3)")


def test_auto_mapping_trial_and_gateway_on_postgres(pg, tmp_path):
    env = make_env(tmp_path, egress_allow="127.0.0.1")
    with env.client:
        resp = env.client.post("/v1/connectors", headers=env.headers(),
                               json={"name": "运行数据库", "type": "postgresql", "secrets": {"password": pg["reader"]},
                                     "config": {"host": "127.0.0.1", "port": pg["port"], "database": "ops",
                                                "user": "reader"}})
        cid = resp.json()["id"]
        tested = env.client.post("/v1/connectors/test", headers=env.headers(), json={"connector_id": cid}).json()
        assert tested["ok"] and tested["summary"] == "连接成功 · 12 张表 · 186 个字段"
        events = run_auto(env)
        done = {d["id"]: d.get("result") for n, d in events if n == "step" and d["state"] == "done"}
        assert done["read_schema"] == "12 张表 · 186 个字段"
        assert done["map_attributes"] == "17 / 18" and done["test"] == "6 个对象 · 通过"
        view = mapping_of(env)
        pump = next(o for o in view["objects"] if o["key"] == "补水泵")
        flow = next(t for t in pump["tables"] if t["name"] == "makeup_flow")
        assert flow["join"]["to"] == ["makeup_flow.pump_no"]
        assert flow["join"]["candidates"][0]["from"] == ["pump_spec.station_no"]

        rev = view["rev"]
        env.client.patch(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=env.headers(**{"If-Match": str(rev)}),
                         json={"ops": [{"op": "set_join", "object": "补水泵", "table": "makeup_flow",
                                        "join": {"from": ["pump_spec.station_no"], "to": ["makeup_flow.station_no"]}}]})
        hour = {"from": "2026-11-29T10:00", "to": "2026-11-29T11:00"}
        sample = {"filters": {"换热站.站号": "S03"}, "time_range": hour}
        trial = env.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/test", headers=env.headers(),
                                json={"object": "补水泵", "sample": sample, "use_draft": True}).json()["results"][0]
        assert trial["row_count"] == 9 and trial["problems"][0]["kind"] == "fanout"
        trial = env.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/test", headers=env.headers(),
                                json={"object": "补水泵", "sample": sample}).json()["results"][0]
        assert trial["ok"] and {r["泵编号"]: r["小时补水量"] for r in trial["rows"]} == {"P-07": 6.2, "P-08": 0.0,
                                                                                    "P-09": 6.4}

        def ask(resource: str, q: str) -> dict:
            body = {"protocol_version": "1.0", "request_id": "r-" + secrets.token_hex(4), "profile": f"{PKG}@1.3.0",
                    "catalog_revision": f"r{rev}", "resource": resource, "operation": "query",
                    "arguments": {"q": q}, "page": {"limit": 100}}
            resp = env.client.post("/v1/query", json=body, headers=env.headers("gateway", user=None))
            assert resp.status_code == 200, resp.text
            return resp.json()

        hourly = ask("补水泵", "3 号站 2026-11-29 每小时小时补水量合计")
        values = [r["小时补水量"] for r in hourly["data"]["rows"]]
        assert len(values) == 24 and round(sum(values) / 24, 1) == 18.6
        circ = ask("一次网", "3 号站 11 月 29 日 平均循环水量")
        assert round(circ["data"]["rows"][0]["循环水量"]) == 1330
        assert "3 号站" in circ["metadata"]["filters"]
