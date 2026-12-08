"""Shared fixtures.

An in-memory SQLite copy of the demo tables (SQLite has no comments, so the test connector adds them), a
fake onto-hub and a fake Swarm token endpoint on ``httpx.MockTransport``. All data is synthetic.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from onto_data.app import create_app
from onto_data.config import Settings
from onto_data.connectors.base import Limits, Source
from onto_data.connectors.sql import SqlConnector
from onto_data.store import Store

PKG = "pkg_demo00000001"
HUB_BASE = "https://onto-hub.example.com"
SWARM_ENDPOINT = "https://swarm.example.com/trust/v1/token"

COMMENTS: dict[str, dict[str, str]] = {
    "station_info": {"": "换热站表", "station_no": "站号", "name": "站名", "district": "片区", "address": "地址"},
    "pump_spec": {"": "补水泵规格表", "pump_id": "泵编号", "station_no": "站号", "model": "型号",
                  "rated_flow": "额定流量 (m³/h)", "max_flow": "最大流量 (m³/h)", "remark": "备注"},
    "pump_status": {"": "补水泵运行状态表", "id": "记录号", "pump_id": "泵编号", "ts": "时间", "state": "运行状态",
                    "freq_hz": "运行频率 (Hz)", "alarm_code": "报警码"},
    "makeup_flow": {"": "补水泵补水量表", "id": "记录号", "station_no": "站号", "pump_no": "泵编号",
                    "net_id": "一次网编号", "ts": "时间", "hourly_m3": "小时补水量 (m³/h)"},
    "net_flow": {"": "一次网流量表", "id": "记录号", "net_id": "一次网编号", "station_no": "站号", "ts": "时间",
                 "circ_m3h": "循环水量 (m³/h)", "supply_temp": "供水温度 (℃)", "return_temp": "回水温度 (℃)"},
    "tank_spec": {"": "补水箱表", "tank_id": "水箱编号", "station_no": "站号", "pump_id": "泵编号",
                  "volume_m3": "容积 (m³)", "level_pct": "液位 (%)"},
    "pressure_point": {"": "定压点表", "point_id": "定压点编号", "net_id": "一次网编号", "set_mpa": "设定压力 (MPa)",
                       "now_mpa": "实测压力 (MPa)"},
    "dispatch_center": {"": "调度中心表", "center_id": "调度中心编号", "name": "名称", "district": "片区",
                        "shift_group": "值班组"},
    "spare_part": {"": "备件库存表", "part_no": "备件编号", "part_name": "备件名称", "qty": "库存数量"},
}

DDL = """
CREATE TABLE station_info (station_no TEXT PRIMARY KEY, name TEXT, district TEXT, address TEXT);
CREATE TABLE pump_spec (pump_id TEXT PRIMARY KEY, station_no TEXT, model TEXT, rated_flow REAL, max_flow REAL,
                        remark TEXT);
CREATE TABLE pump_status (id INTEGER PRIMARY KEY, pump_id TEXT, ts TIMESTAMP, state TEXT, freq_hz REAL,
                          alarm_code TEXT);
CREATE TABLE makeup_flow (id INTEGER PRIMARY KEY, station_no TEXT, pump_no TEXT, net_id TEXT, ts TIMESTAMP,
                          hourly_m3 REAL);
CREATE TABLE net_flow (id INTEGER PRIMARY KEY, net_id TEXT, station_no TEXT, ts TIMESTAMP, circ_m3h REAL,
                       supply_temp REAL, return_temp REAL);
CREATE TABLE tank_spec (tank_id TEXT PRIMARY KEY, station_no TEXT, pump_id TEXT, volume_m3 REAL, level_pct REAL);
CREATE TABLE pressure_point (point_id TEXT PRIMARY KEY, net_id TEXT, set_mpa REAL, now_mpa REAL);
CREATE TABLE dispatch_center (center_id TEXT PRIMARY KEY, name TEXT, district TEXT, shift_group TEXT);
CREATE TABLE spare_part (part_no TEXT PRIMARY KEY, part_name TEXT, qty INTEGER);
"""

PUMPS = [("P-07", "S03", "BZ-80", 45.0, 52.0), ("P-08", "S03", "BZ-80", 45.0, 52.0),
         ("P-09", "S03", "BZ-100", 60.0, 70.0), ("P-10", "S04", "BZ-100", 60.0, 70.0),
         ("P-11", "S04", "BZ-80", 45.0, 52.0)]
FLOW_10H = {"P-07": 6.2, "P-08": 0.0, "P-09": 6.4, "P-10": 7.0, "P-11": 5.0}


def seed(engine) -> None:
    with engine.begin() as conn:
        for stmt in DDL.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))
        for no, name, district in [("S03", "3 号站", "西区"), ("S04", "4 号站", "西区")]:
            conn.execute(text("INSERT INTO station_info VALUES (:a, :b, :c, '示例路')"),
                         {"a": no, "b": name, "c": district})
        for pump in PUMPS:
            conn.execute(text("INSERT INTO pump_spec VALUES (:a, :b, :c, :d, :e, NULL)"),
                         dict(zip("abcde", pump)))
        for hour in (9, 10):
            ts = f"2026-11-29 {hour:02d}:00:00"
            for pump_id, station, *_ in PUMPS:
                state = "停止" if pump_id == "P-08" else "运行"
                conn.execute(text("INSERT INTO pump_status (pump_id, ts, state, freq_hz) VALUES (:p, :t, :s, :f)"),
                             {"p": pump_id, "t": ts, "s": state, "f": 0.0 if pump_id == "P-08" else 45.0 + hour / 10})
                value = FLOW_10H[pump_id] if hour == 10 else FLOW_10H[pump_id] + 1.0
                net = "N1" if station == "S03" else "N2"
                conn.execute(text("INSERT INTO makeup_flow (station_no, pump_no, net_id, ts, hourly_m3) "
                                  "VALUES (:s, :p, :n, :t, :v)"),
                             {"s": station, "p": pump_id, "n": net, "t": ts, "v": value})
            for station, net in [("S03", "N1"), ("S04", "N2")]:
                conn.execute(text("INSERT INTO net_flow (net_id, station_no, ts, circ_m3h, supply_temp, return_temp) "
                                  "VALUES (:n, :s, :t, 1330, 86, 53)"), {"n": net, "s": station, "t": ts})
        conn.execute(text("INSERT INTO tank_spec VALUES ('T-03', 'S03', 'P-07', 30, 64), "
                          "('T-04', 'S04', 'P-10', 20, 72)"))
        conn.execute(text("INSERT INTO pressure_point VALUES ('DY-01', 'N1', 0.3, 0.288)"))
        conn.execute(text("INSERT INTO dispatch_center VALUES ('DC-01', '西区调度中心', '西区', '乙班')"))
        conn.execute(text("INSERT INTO spare_part VALUES ('BJ-001', '机械密封', 12)"))


def sqlite_engine():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    seed(engine)
    return engine


class CommentedSqlite(SqlConnector):
    """The demo tables in SQLite, with the comments PostgreSQL would have."""

    def schema(self, max_tables: int = 500) -> dict[str, Any]:
        schema = super().schema(max_tables)
        for table in schema["tables"]:
            notes = COMMENTS.get(table["name"], {})
            table["comment"] = notes.get("", "")
            for col in table["columns"]:
                col["comment"] = notes.get(col["name"], "")
        return schema


@pytest.fixture
def engine():
    return sqlite_engine()


@pytest.fixture
def sql_conn(engine) -> CommentedSqlite:
    return CommentedSqlite(Source("con_test", "sqlite", {}), limits=Limits(), engine_factory=lambda: engine)


# ---------------------------------------------------------------- the demo package as onto-hub serves it
def _attrs(*names: str, types: dict[str, str] | None = None) -> list[dict[str, Any]]:
    types = types or {}
    return [{"key": n, "name": n, "type": types.get(n, "string"), "unit": ""} for n in names]


NUM = "number"
OBJECTS: dict[str, dict[str, Any]] = {
    "补水泵": {"attributes": _attrs("泵编号", "型号", "额定流量", "运行状态", "运行频率", "小时补水量",
                                 types={"额定流量": NUM, "运行频率": NUM, "小时补水量": NUM}),
            "relations": [{"label": "归属", "target": "object:换热站", "direction": "out"},
                          {"label": "补水", "target": "object:一次网", "direction": "out"}]},
    "一次网": {"attributes": _attrs("循环水量", "供水温度", "回水温度",
                                 types={"循环水量": NUM, "供水温度": NUM, "回水温度": NUM}),
            "relations": [{"label": "供热", "target": "object:换热站", "direction": "out"}]},
    "换热站": {"attributes": _attrs("站号", "站名", "片区"), "relations": []},
    "补水箱": {"attributes": _attrs("容积", "液位", types={"容积": NUM, "液位": NUM}),
            "relations": [{"label": "供水", "target": "object:补水泵", "direction": "out"}]},
    "定压点": {"attributes": _attrs("设定压力", "实测压力", types={"设定压力": NUM, "实测压力": NUM}),
            "relations": [{"label": "监测", "target": "object:一次网", "direction": "out"}]},
    "调度中心": {"attributes": _attrs("名称", "值班电话"), "relations": []},
}


class FakeHub:
    """onto-hub on a MockTransport: roles per user, the demo package, version registration.

    A call without a user acts for onto-data itself and sees the package, as in onto-hub. ``deleted`` lists
    packages onto-hub has deleted, ``reachable = False`` makes every call fail to connect, ``foreign_404``
    answers like something other than onto-hub (a plain 404 page).
    """

    def __init__(self) -> None:
        self.roles: dict[str, str] = {"u-owner": "owner", "u-builder": "builder", "u-asker": "asker"}
        self.versions: dict[str, dict[str, Any]] = {"1.3.0": {"version": "1.3.0", "parent": "1.2.0"},
                                                    "1.2.0": {"version": "1.2.0", "parent": None}}
        self.calls: list[httpx.Request] = []
        self.registered: list[dict[str, Any]] = []
        self.deleted: set[str] = set()
        self.reachable = True
        self.foreign_404 = False

    def user_of(self, request: httpx.Request) -> str | None:
        token = request.headers.get("x-delegation-token")
        if token:
            payload = token.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            return claims.get("sub")
        return request.headers.get("x-user-id")

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if not self.reachable:
            raise httpx.ConnectError("onto-hub is down", request=request)
        path = unquote(request.url.path)
        parts = path.strip("/").split("/")
        known = parts[:2] == ["v1", "packages"] and len(parts) >= 3 and parts[2] == PKG
        if not known or PKG in self.deleted:
            if self.foreign_404:
                return httpx.Response(404, text="Not Found")
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
        if len(parts) == 3:
            user = self.user_of(request)
            if user is None:
                return httpx.Response(200, json={"id": PKG, "name": "换热站运维本体", "access": {"role": "owner"}})
            role = self.roles.get(user)
            if role is None:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
            return httpx.Response(200, json={"id": PKG, "name": "换热站运维本体", "access": {"role": role}})
        if parts[3] == "versions" and len(parts) == 4 and request.method == "POST":
            body = json.loads(request.content)
            parent = body["parent"]
            major, minor, patch = parent.split(".")
            version = f"{major}.{minor}.{int(patch) + 1}"
            self.versions[version] = {"version": version, "parent": parent, "kind": "revision"}
            self.registered.append(body)
            return httpx.Response(201, json=self.versions[version])
        version = parts[4]
        if version not in self.versions:
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
        if len(parts) == 5:
            return httpx.Response(200, json=self.versions[version])
        if parts[5] == "graph":
            nodes = [{"id": f"object:{k}", "type": "object", "key": k, "label": k,
                      "attributes_count": len(v["attributes"])} for k, v in OBJECTS.items()]
            return httpx.Response(200, json={"nodes": nodes, "edges": []})
        if parts[5] == "entries":
            key = parts[6].removeprefix("object:")
            obj = OBJECTS.get(key)
            if obj is None:
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
            entry = {"id": f"object:{key}", "type": "object", "key": key, "title": key, "aliases": [],
                     "summary": f"{key}（示例）", "attributes": obj["attributes"], "relations": obj["relations"]}
            return httpx.Response(200, json=entry)
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})


class FakeSwarm:
    """Swarm's ``POST /trust/v1/token``: re-signs the presented delegation for ``onto-hub``."""

    def __init__(self, minter) -> None:
        self.minter = minter
        self.calls: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        presented = request.headers.get("authorization", "").removeprefix("Bearer ")
        self.calls.append({"body": body, "presented": presented})
        payload = presented.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        token = self.minter.mint(audience=body["audience"], user=claims["sub"], scope=body["scope"],
                                 actor=body.get("actor") or "plugin:kb-onto")
        return httpx.Response(200, json={"token": token})


def key_env() -> dict[str, str]:
    names = ("ONTODATA_PLUGIN_KEY", "ONTODATA_HUB_KEY", "ONTODATA_GATEWAY_KEY", "ONTOHUB_DATA_KEY")
    return {name: secrets.token_urlsafe(24) for name in names}


KEYS = "plugin=ONTODATA_PLUGIN_KEY:read,manage;hub=ONTODATA_HUB_KEY:read,manage;gateway=ONTODATA_GATEWAY_KEY:query"


class Env:
    def __init__(self, client: TestClient, keys: dict[str, str], hub: FakeHub, store: Store, app) -> None:
        self.client = client
        self.keys = keys
        self.hub = hub
        self.store = store
        self.app = app

    @property
    def state(self):
        return self.app.state.onto_data

    def headers(self, key: str = "plugin", user: str | None = "u-owner", **extra: str) -> dict[str, str]:
        name = {"plugin": "ONTODATA_PLUGIN_KEY", "hub": "ONTODATA_HUB_KEY", "gateway": "ONTODATA_GATEWAY_KEY"}[key]
        out = {"Authorization": f"Bearer {self.keys[name]}"}
        if user:
            out["X-User-Id"] = user
        out.update(extra)
        return out


def make_env(tmp_path, *, opener=None, trust_mode: str = "off", verifier=None, swarm=None, llm_transport=None,
             hub: FakeHub | None = None, **settings_overrides: Any) -> Env:
    keys = key_env()
    hub = hub or FakeHub()
    for name, value in keys.items():
        os.environ[name] = value
    settings = Settings(keys=KEYS, state_dir=str(tmp_path), secret_key=base64.b64encode(os.urandom(32)).decode(),
                        hub_url=HUB_BASE, hub_key=keys["ONTOHUB_DATA_KEY"], trust_mode=trust_mode,
                        swarm_token_url=SWARM_ENDPOINT if swarm else "",
                        llm_base_url="https://llm.example.com/v1" if llm_transport else "",
                        llm_model="m" if llm_transport else "", **settings_overrides)
    store = Store(tmp_path / "onto-data.db")
    app = create_app(settings, store=store, hub_transport=httpx.MockTransport(hub.handle), opener=opener,
                     verifier=verifier, swarm_transport=httpx.MockTransport(swarm.handle) if swarm else None,
                     llm_transport=llm_transport, env=keys)
    client = TestClient(app)
    return Env(client, keys, hub, store, app)


def sqlite_opener(engine):
    def opener(source: Source):
        return CommentedSqlite(Source(source.id, "sqlite", source.config, source.secrets, source.name),
                               limits=Limits(), engine_factory=lambda: engine)
    return opener


@pytest.fixture
def env(tmp_path, engine):
    e = make_env(tmp_path, opener=sqlite_opener(engine))
    with e.client:
        yield e


def add_connector(env: Env, name: str = "运行数据库") -> str:
    resp = env.client.post("/v1/connectors", headers=env.headers(),
                           json={"name": name, "type": "postgresql",
                                 "config": {"host": "db.example.com", "database": "ops", "user": "reader"},
                                 "secrets": {"password": secrets.token_urlsafe(12)}})
    if resp.status_code != 201:
        raise AssertionError(resp.text)
    return resp.json()["id"]


def run_auto(env: Env, version: str = "1.3.0", **body: Any) -> list[tuple[str, dict[str, Any]]]:
    resp = env.client.post(f"/v1/packages/{PKG}/versions/{version}/mapping/auto", headers=env.headers(), json=body)
    if resp.status_code != 202:
        raise AssertionError(resp.text)
    return job_events(env, resp.json()["job_id"])


def job_events(env: Env, job_id: str) -> list[tuple[str, dict[str, Any]]]:
    """A job's events, read until its stream ends."""
    events = []
    with env.client.stream("GET", f"/v1/jobs/{job_id}/events", headers=env.headers()) as stream:
        name = None
        for line in stream.iter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: ") and name:
                events.append((name, json.loads(line[6:])))
                name = None
    return events


@pytest.fixture
def mapped(env):
    """The demo package mapped by the automatic configuration onto the SQLite tables."""
    env.connector_id = add_connector(env)
    events = run_auto(env)
    last = events[-1]
    if last[0] != "finished" or not last[1].get("ok"):
        raise AssertionError(last)
    return env


def mapping_of(env: Env, version: str = "1.3.0") -> dict[str, Any]:
    resp = env.client.get(f"/v1/packages/{PKG}/versions/{version}/mapping", headers=env.headers())
    if resp.status_code != 200:
        raise AssertionError(resp.text)
    return resp.json()
