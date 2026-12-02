"""Fakes for the run tests: the registry, and the services onto-hub calls (all data synthetic).

The scenario is the prototype's: a heat-exchange station maintenance package, a knowledge base of
operating rules, a data source with two tables. Hosts are reserved example names; keys are generated.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any
from urllib.parse import parse_qs

import httpx

PID = "pkg_demo00000001"
KB = "kb_a"
HOSTS = {
    "modeling": "modeling.example.org", "consumer": "consumer.example.org", "data": "data.example.org",
    "kbgw": "kbgw.example.org", "llm": "llm.example.org", "swarm": "swarm.example.org",
}
SCRIPT_SOURCE = "def run(station, day):\n    rate = round(makeup / circ * 100, 2)\n    return result(loss_rate=rate)\n"
RULE_QUOTE = "一次网小时失水率超过循环水量的 1% 时，值班员应在 15 分钟内报告调度中心"


DATA_GATEWAY = "https://data.example.org/gateway"


def url(name: str) -> str:
    return "https://" + HOSTS[name]


def _entry(kind: str, key: str, **extra: Any) -> dict:
    base = {"id": f"{kind}:{key}", "type": kind, "key": key, "title": key, "path": f"{kind}s/{key}.md",
            "aliases": [], "summary": f"{key}的说明", "attributes": [], "relations": [], "referenced_by": [],
            "uses": [], "sources": []}
    base.update(extra)
    return base


def demo_entries() -> list[dict]:
    rule_doc = {"kind": "kb", "kb_id": KB, "doc_id": "doc_p", "title": "一次网运行调度规程（2025 修订）.pdf",
                "kb_name": "换热站运维知识库", "folder": "运行规程/一次网", "page": 12, "locator": "4.2 节"}
    return [
        _entry("object", "换热站"), _entry("object", "一次网", aliases=["高温网"]),
        _entry("object", "补水泵", aliases=["补水装置"]), _entry("object", "补水箱"), _entry("object", "定压点"),
        _entry("object", "板式换热器"), _entry("object", "调度中心"),
        _entry("operation", "失水率计算", uses=[{"id": "object:补水泵"}, {"id": "object:一次网"},
                                             {"id": "script:calc_loss_rate"}]),
        _entry("metric", "失水率", uses=[{"id": "operation:失水率计算"}, {"id": "object:一次网"}]),
        _entry("rule", "失水率超限上报", uses=[{"id": "metric:失水率"}],
               sources=[{"anchor": "file:resource/others/一次网运行调度规程.pdf#p:12", "quote": RULE_QUOTE,
                         "doc": rule_doc, "resolvable": True}]),
        _entry("script", "calc_loss_rate", path="scripts/calc_loss_rate.py", title="calc_loss_rate.py"),
    ]


def demo_relations() -> list[dict]:
    return [
        {"source": "object:一次网", "label": "供热", "target": "object:换热站"},
        {"source": "object:补水泵", "label": "补水", "target": "object:一次网"},
        {"source": "rule:失水率超限上报", "label": "上报给", "target": "object:调度中心"},
        {"source": "object:换热站", "label": "包含", "target": "object:板式换热器"},
        {"source": "object:补水箱", "label": "供水", "target": "object:补水泵"},
        {"source": "object:定压点", "label": "监测", "target": "object:一次网"},
    ]


def package_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("package/scripts/calc_loss_rate.py", SCRIPT_SOURCE)
        archive.writestr("package/rules/失水率超限上报.md", "# 失水率超限上报\n")
    return buffer.getvalue()


class FakeRegistry:
    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.roles: dict[str, str] = {"alice": "builder", "bob": "builder", "carol": "asker", "local": "owner"}
        self.packages = {PID: {"id": PID, "name": "换热站运维本体", "status": "published", "current_version": "1.2.0",
                               "latest_version": "1.2.0"}}
        self.versions = {(PID, "1.2.0"): self._version("1.2.0", origin={"kind": "modeling"})}
        self.calls: list[tuple[str, Any]] = []
        zip_file = tmp_path / "pkg-1.2.0.zip"
        zip_file.write_bytes(package_zip())
        self.zip_file = str(zip_file)

    @staticmethod
    def _version(number: str, origin: dict) -> dict:
        return {"version": number, "kind": "release", "origin": origin, "digest": "sha256:" + "0" * 64,
                "is_current": True, "counts": {"objects": 7, "operations": 1, "rules": 1, "metrics": 1},
                "health": {"provenance": {"with": 50, "total": 55}}}

    async def get_package(self, package_id: str) -> dict | None:
        return self.packages.get(package_id)

    def list_packages(self, caller) -> list[tuple[dict, str]]:
        return [(row, "owner") for row in self.packages.values()]

    async def get_version(self, package_id: str, version: str) -> dict | None:
        return self.versions.get((package_id, version))

    async def current_version(self, package_id: str) -> str | None:
        return (self.packages.get(package_id) or {}).get("current_version")

    async def create_package(self, *, name: str, description: str, owner: str, extends: dict | None = None) -> dict:
        pid = f"pkg_new{len(self.packages):09d}"
        self.packages[pid] = {"id": pid, "name": name, "status": "building", "current_version": None,
                              "latest_version": None}
        self.roles.setdefault(owner, "owner")
        self.calls.append(("create_package", {"name": name, "owner": owner}))
        return self.packages[pid]

    async def set_building(self, package_id: str, *, run_id: str | None, progress: dict | None) -> None:
        self.calls.append(("set_building", {"package_id": package_id, "run_id": run_id, "progress": progress}))

    async def register_release(self, package_id: str, *, zip_bytes: bytes, origin: dict, created_by: dict,
                               delegation: Any = None) -> dict:
        package = self.packages[package_id]
        latest = package.get("latest_version")
        number = "1.0.0" if not latest else f"1.{int(latest.split('.')[1]) + 1}.0"
        version = self._version(number, origin)
        self.versions[(package_id, number)] = version
        package.update(current_version=number, latest_version=number)
        self.calls.append(("register_release", {"zip": zip_bytes, "origin": origin, "created_by": created_by}))
        return version

    def zip_path(self, package_id: str, version: str) -> str:
        return self.zip_file

    async def entries(self, package_id: str, version: str) -> list[dict]:
        return demo_entries()

    async def relations(self, package_id: str, version: str) -> list[dict]:
        return demo_relations()

    async def resolve_anchor(self, package_id: str, anchor: str) -> dict | None:
        if "调度规程" not in anchor:
            return None
        return {"kind": "kb", "kb_id": KB, "doc_id": "doc_p", "title": "一次网运行调度规程（2025 修订）.pdf",
                "kb_name": "换热站运维知识库", "folder": "运行规程/一次网", "page": 13, "locator": "4.1 节"}

    async def remember_material(self, package_id: str, *, path: str, source: dict) -> None:
        self.calls.append(("remember_material", {"path": path, "source": source}))

    async def role_of(self, caller, package_id: str) -> str | None:
        return self.roles.get(caller.user or "")

    async def note_session(self, package_id: str, version: str, *, session_id: str, agent: str) -> None:
        self.calls.append(("note_session", {"version": version, "session_id": session_id, "agent": agent}))

    async def note_question(self, package_id: str, version: str, *, session_id: str) -> None:
        self.calls.append(("note_question", {"version": version, "session_id": session_id}))

    def called(self, name: str) -> list[Any]:
        return [args for n, args in self.calls if n == name]


def sse(events: list[tuple[int, str, dict]]) -> str:
    return "".join(f"id: {seq}\nevent: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                   for seq, kind, data in events)


def _json(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


def _sse_response(events: list[tuple[int, str, dict]], after: int) -> httpx.Response:
    body = sse([e for e in events if e[0] > after])
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


MODELING_PHASE_1 = [
    (1, "steps", {"items": [{"id": "research", "title": "资料分析", "state": "running"},
                            {"id": "objects", "title": "提取对象", "state": "pending"}]}),
    (2, "materials", {"groups": [{"name": "运行规程/一次网", "used": 0, "total": 18},
                                 {"name": "运行规程/应急处置", "used": 0, "total": 7},
                                 {"name": "运行规程/二次网", "used": 0, "total": 21}], "read_pct": 0, "done": False}),
    (3, "materials", {"groups": [{"name": "运行规程/一次网", "used": 12, "total": 18},
                                 {"name": "运行规程/应急处置", "used": 4, "total": 7},
                                 {"name": "运行规程/二次网", "used": 0, "total": 21}], "read_pct": 100, "done": True}),
    (4, "steps", {"items": [{"id": "research", "state": "done", "result": "16 份"},
                            {"id": "objects", "state": "running"}]}),
    (5, "message", {"text": "提取对象：18 个，和 v1.2.0 一致；有一处要你确认。"}),
    (6, "question", {"question_id": "q1", "title": "「补水装置」和已有对象「补水泵」是同一个吗？",
                     "background": "补水装置启停由定压点压力控制，压力低于设定值 0.02 MPa 时自动启动。",
                     "anchors": ["file:resource/others/一次网运行调度规程.pdf#p:13"], "allow_custom": True,
                     "options": [{"id": "o1", "label": "同一个，作为别名合并", "recommended": True},
                                 {"id": "o2", "label": "不同，新建对象", "recommended": False},
                                 {"id": "o3", "label": "先跳过", "recommended": False}]}),
    (7, "steps", {"items": [{"id": "research", "state": "done", "result": "16 份"},
                            {"id": "objects", "state": "done", "result": "18"},
                            {"id": "operations", "state": "waiting_user"}]}),
    (8, "finished", {"state": "waiting_user"}),
]
_DONE_STEPS = ("research", "objects", "operations", "rules_metrics", "validate")
MODELING_PHASE_2 = [
    (9, "question.resolved", {"question_id": "q1", "option_id": "o1", "by": "user"}),
    (10, "message", {"text": "提取操作：新增「管网泄漏处置」「分段关阀」「补水量核算」。"}),
    (11, "message.delta", {"text": "提取规则与指标：新增 3 条规则，"}),
    (12, "message.delta", {"text": "修改「失水率超限上报」阈值 1.5% → 1%。"}),
    (13, "message", {"text": "提取规则与指标：新增 3 条规则，修改「失水率超限上报」阈值 1.5% → 1%。"}),
    (14, "changes", {"added": {"operations": 3, "rules": 3},
                     "added_items": [{"type": "operation", "key": "管网泄漏处置", "name": "管网泄漏处置"},
                                     {"type": "operation", "key": "分段关阀", "name": "分段关阀"},
                                     {"type": "operation", "key": "补水量核算", "name": "补水量核算"},
                                     {"type": "rule", "key": "泄漏查漏启动", "name": "泄漏查漏启动"},
                                     {"type": "rule", "key": "分段关阀审批", "name": "分段关阀审批"},
                                     {"type": "rule", "key": "补水量偏差检查", "name": "补水量偏差检查"}],
                     "modified": [{"type": "rule", "key": "失水率超限上报", "name": "失水率超限上报",
                                   "summary": "阈值 1.5% → 1%"},
                                  {"type": "object", "key": "补水泵", "name": "补水泵", "summary": "修改「补水泵」"}],
                     "removed": [{"type": "metric", "key": "旧补水指标", "name": "旧补水指标"}]}),
    (15, "check", {"passed": True, "items": [
        {"id": "structure", "label": "结构", "status": "ok", "value": "ok", "blocking": True},
        {"id": "provenance", "label": "出处", "status": "warn", "value": "48 / 55", "blocking": False},
        {"id": "mapping", "label": "映射", "status": "warn", "value": "0 / 18", "blocking": False}]}),
    (16, "ready_to_publish", {"counts": {"objects": 18, "operations": 11, "rules": 13, "metrics": 6, "scripts": 7},
                              "delta": {"operations": 3, "rules": 3}}),
    (17, "steps", {"items": [{"id": s, "state": "done"} for s in _DONE_STEPS]
                   + [{"id": "publish", "state": "pending"}]}),
    (18, "finished", {"state": "completed"}),
]

QUERY_ARGS_PUMP = {"resource": "补水泵", "arguments": {"filters": {"换热站.站号": "3 号站"},
                                                     "time_range": {"from": "2026-11-29T00:00:00",
                                                                    "to": "2026-11-30T00:00:00"}}}
QUERY_ARGS_NET = {"resource": "一次网", "arguments": {"filters": {"换热站.站号": "3 号站"},
                                                    "time_range": {"from": "2026-11-29T00:00:00",
                                                                   "to": "2026-11-30T00:00:00"}}}
ANSWER_1 = "3 号站 11 月 29 日失水率 1.40%，超过 1% 的上报线。\n\n- 小时补水量 18.6 m³/h，循环水量 1,330 m³/h\n"
ANSWER_2 = ("- 失水率 = 18.6 ÷ 1,330 × 100% = 1.40%\n\n应在 15 分钟内报告调度中心，按失水率超限上报执行。\n\n"
            "未超过 2%，暂不需要启动查漏。")
CONSUMER_EVENTS = [
    (1, "tool.started", {"call_id": "c0", "kind": "read_ontology", "target": {"type": "root", "key": None},
                         "input": {}}),
    (2, "tool.finished", {"call_id": "c0", "status": "ok", "elapsed_ms": 5, "summary": "根目录", "output": {}}),
    (3, "tool.started", {"call_id": "c1", "kind": "query_data", "target": {"type": "object", "key": "补水泵"},
                         "input": QUERY_ARGS_PUMP}),
    (4, "tool.finished", {"call_id": "c1", "status": "ok", "elapsed_ms": 31, "summary": "24 行",
                          "output": {"row_count": 24, "request_ids": ["req-1"]}, "truncated": False}),
    (5, "tool.started", {"call_id": "c2", "kind": "query_data", "target": {"type": "object", "key": "一次网"},
                         "input": QUERY_ARGS_NET}),
    (6, "tool.finished", {"call_id": "c2", "status": "ok", "elapsed_ms": 12, "summary": "1 行",
                          "output": {"row_count": 1, "request_ids": ["req-2"]}}),
    (7, "tool.started", {"call_id": "c3", "kind": "run_script", "target": {"type": "operation", "key": "失水率计算"},
                         "input": {"operation_key": "失水率计算",
                                   "arguments": {"station": "S03", "day": "2026-11-29", "makeup_m3h": 18.6,
                                                 "circ_m3h": 1330}}}),
    (8, "tool.finished", {"call_id": "c3", "status": "ok", "elapsed_ms": 400, "summary": "ok",
                          "output": {"result": {"失水率": 1.4, "over_report": True, "over_leak": False}}}),
    (9, "tool.started", {"call_id": "c4", "kind": "read_ontology", "target": {"type": "rule", "key": "失水率超限上报"},
                         "input": {}}),
    (10, "tool.finished", {"call_id": "c4", "status": "ok", "elapsed_ms": 4, "summary": "规则", "output": {}}),
    (11, "answer.delta", {"text": ANSWER_1}),
    (12, "answer.delta", {"text": ANSWER_2}),
    (13, "finished", {"state": "completed", "content": ANSWER_1 + ANSWER_2,
                      "usage": {"input_tokens": 100, "output_tokens": 50}}),
]


def query_log(request_id: str) -> list[dict]:
    connector = {"id": "con_000000000001", "name": "运行数据库", "type": "postgresql"}
    if request_id == "req-1":
        rows = [{"hour": f"{h:02d}:00", "makeup_m3h": 18.2 if h % 2 else 19.0} for h in range(24)]
        sql = ("SELECT date_trunc('hour', ts) AS hour, sum(hourly_m3) AS makeup_m3h FROM makeup_flow "
               "WHERE station_no = 'S03' GROUP BY 1 ORDER BY 1")
        return [{"query_id": "q_1", "request_id": request_id, "resource": "补水泵", "operation": "list",
                 "connector": connector, "statements": [{"language": "sql", "text": sql}],
                 "columns": ["hour", "makeup_m3h"], "rows": rows, "row_count": 24, "elapsed_ms": 31,
                 "account": "readonly", "at": "2026-11-30T08:00:00+00:00"}]
    if request_id == "req-2":
        sql = "SELECT avg(circ_m3h) AS circ_m3h FROM net_flow WHERE station_no = 'S03'"
        return [{"query_id": "q_2", "request_id": request_id, "resource": "一次网", "operation": "list",
                 "connector": connector, "statements": [{"language": "sql", "text": sql}],
                 "columns": [{"name": "circ_m3h"}], "rows": [{"circ_m3h": 1330}], "row_count": 1, "elapsed_ms": 12,
                 "account": "readonly", "at": "2026-11-30T08:00:00+00:00"}]
    return []


KB_DOCS = [
    {"id": "doc_p", "kb_id": KB, "title": "一次网运行调度规程（2025 修订）.pdf", "file_name": "调度规程.pdf",
     "file_type": "pdf", "folder_path": "运行规程/一次网", "parse_status": "completed"},
    {"id": "doc_e", "kb_id": KB, "title": "应急处置预案.docx", "file_name": "预案.docx", "file_type": "docx",
     "folder_path": "运行规程/应急处置", "parse_status": "completed"},
    {"id": "doc_m", "kb_id": KB, "title": "设备手册.pdf", "file_name": "手册.pdf", "file_type": "pdf",
     "folder_path": "设备手册", "parse_status": "completed"},
]
SEARCH_HITS = [
    {"chunk_id": "ch1", "doc_id": "doc_p", "kb_id": KB, "title": "一次网运行调度规程（2025 修订）.pdf",
     "content": RULE_QUOTE + "，说明失水量、补水泵运行台数和定压点压力。", "locators": [{"page": 12}],
     "context_header": "第四章 失水与补水 > 4.2 节", "anchor_id": "doc_p:text:3", "score": 3.0},
    {"chunk_id": "ch2", "doc_id": "doc_l", "kb_id": KB, "title": "管网泄漏处置流程.pdf",
     "content": "小时失水率超过 2% 时启动查漏。", "locators": [{"page": 2}], "context_header": "", "score": 2.0},
    {"chunk_id": "ch3", "doc_id": "doc_r", "kb_id": KB, "title": "失水补水管理规定.docx",
     "content": "第三条 补水量按小时汇总。", "locators": [], "context_header": "第 3 条", "score": 1.0},
]
CHUNKS_P = [
    {"id": "k0", "seq": 0, "content": "## 第三章 运行\n\n总则。", "source_locators": [{"page": 11}]},
    {"id": "k1", "seq": 1,
     "content": "## 第四章　失水与补水\n\n### 4.1　一般规定\n\n一次网补水由热源厂定压补水系统承担。",
     "source_locators": [{"page": 12}]},
    {"id": "k2", "seq": 2,
     "content": "### 4.2　失水量控制\n\n" + RULE_QUOTE + "，说明失水量、补水泵运行台数和定压点压力。\n\n"
     "小时失水率超过 2% 时按《管网泄漏处置流程》启动查漏。", "source_locators": [{"page": 12}]},
]


# a regulation as PDF parsers write it: a page is a blank-line block with the running header and 「— N —」; the chunk
# starts on the page before the clause the answer cites
CHUNKS_Q = [
    {"id": "q0", "seq": 0, "source_locators": [{"page": 11}, {"page": 12}, {"page": 13}],
     "content": "设备巡检规程（试行） 第三章 运行记录\n3.9 交接班\n交接班时应说明设备状态和未完成的工单。\n— 11 —\n\n"
                "设备巡检规程（试行） 第四章 失水与补水\n— 12 —\n第四章 失水与补水\n4.1 一般规定\n"
                "补水由定压补水系统承担，各站不得擅自从管网取水。\n4.2 失水量控制\n"
                "小时失水率超过 1% 时，值班员应在 15 分钟内报告调度中心，说明失水量和补水\n"
                "泵运行台数。\n\n"
                "设备巡检规程（试行） 第四章 失水与补水\n— 13 —\n4.3 补水与定压\n补水装置启停由定压点压力控制。"},
]
# a Word document: no pages, one article per paragraph
CHUNKS_G = [{"id": "g0", "seq": 0, "source_locators": [],
             "content": "# 补水管理规定\n\n第 3 条　失水率超过 1% 的，当班人员应立即报告调度。\n\n"
                        "第 4 条　补水量按站逐日汇总。\n\n第 7 条　失水率连续三日超过 1% 的站列为重点排查对象。"}]
SEARCH_HIT_G = {"chunk_id": "g0", "doc_id": "doc_g", "kb_id": KB, "title": "补水管理规定.docx",
                "content": CHUNKS_G[0]["content"], "locators": [], "context_header": "", "score": 3.0}
SEARCH_HIT_Q = {"chunk_id": "q0", "doc_id": "doc_q", "kb_id": KB, "title": "设备巡检规程（试行）.pdf",
                "content": CHUNKS_Q[0]["content"], "locators": [{"page": 11}, {"page": 12}, {"page": 13}],
                "context_header": "", "score": 4.0}


class FakeServices:
    """One MockTransport handler for every downstream service."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answered: list[dict] = []
        self.uploads: list[dict] = []
        self.workspaces: list[dict] = []
        self.mapped = False
        self.consumer_runs: list[dict] = []
        self.consumer_sessions: list[dict] = []
        # consumer-adapter's GET /v1/runtime sandbox (an older adapter: no ``effective``)
        self.sandbox: dict = {"mode": "jiuwenbox", "network": "off", "files": "read_only_package", "timeout_s": 10}
        self.consumer_puts: list[dict] = []
        self.auto_jobs: list[dict] = []
        self.llm_replies: list[dict] = []
        self.llm_calls: list[dict] = []
        self.tokens_issued: list[dict] = []
        self.token_factory = None
        # a list of events, or a function of the run request (to cite the context IDs it was given)
        self.consumer_events = CONSUMER_EVENTS
        # the modeling run's events up to its first stop (the question)
        self.modeling_phase_1 = MODELING_PHASE_1
        self.search_hits = SEARCH_HITS
        self.chunks = {"doc_p": CHUNKS_P, "doc_q": CHUNKS_Q, "doc_g": CHUNKS_G}
        self.release_hub_ref = {"ontology_id": "ont_1", "release_id": "rel_1", "package_digest": "sha256:" + "1" * 64}

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        for name, value in HOSTS.items():
            if host == value:
                return getattr(self, f"_{name}")(request)
        return _json({"error": {"code": "not_found", "message": host}}, 404)

    def seen(self, host: str, path_part: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == HOSTS[host] and path_part in r.url.path]

    @staticmethod
    def _body(request: httpx.Request) -> Any:
        try:
            return json.loads(request.content or b"{}")
        except ValueError:
            return {}

    @staticmethod
    def _after(request: httpx.Request) -> int:
        return int(parse_qs(request.url.query.decode()).get("after", ["0"])[0])

    # ---- modeling adapter --------------------------------------------------------------

    def _modeling(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path == "/v1/capabilities":
            return _json({"contract": "modeling-agent/v1", "features": [],
                          "provider": {"type": "onto-modeling", "version": "0.9.0", "label": "建模"},
                          "limits": {"max_material_mb": 20, "max_materials": 500}})
        if path == "/v1/health":
            return _json({"ok": True, "engine": {"reachable": True}})
        if path == "/v1/workspaces" and method == "POST":
            self.workspaces.append(self._body(request))
            return _json({"workspace_id": "mw_1"}, 201)
        if path == "/v1/workspaces/mw_1" and method == "GET":
            return _json({"workspace_id": "mw_1", "state": "idle"})
        if path.endswith("/materials") and method == "GET":
            return _json([{"material_id": f"m{i + 1}", "path": f"resource/others/{u['source']['doc_id']}.pdf",
                           "source": u["source"], "state": "converted"} for i, u in enumerate(self.uploads)])
        if path.endswith("/materials") and method == "POST":
            text = request.content.decode("utf-8", "replace")
            meta = json.loads(text.split('name="meta"', 1)[1].split("\r\n\r\n", 1)[1].split("\r\n--", 1)[0])
            self.uploads.append(meta)
            path = f"resource/others/{meta['source']['doc_id']}.pdf"
            return _json({"material_id": f"m{len(self.uploads)}", "path": path}, 201)
        if path.endswith("/runs") and method == "POST":
            return _json({"run_id": "mr_1"}, 201)
        if path.endswith("/events"):
            after = self._after(request)
            events = self.modeling_phase_1 + (MODELING_PHASE_2 if self.answered else [])
            return _sse_response(events, after)
        if "/questions/" in path:
            self.answered.append(self._body(request))
            return _json({})
        if path.endswith("/releases") and method == "POST":
            return _json({"release_ref": "r-0.1.7", "digest": "sha256:" + "2" * 64,
                          "created_at": "2026-11-30T08:00:00Z",
                          "hub_ref": self.release_hub_ref})
        if path.endswith("/package.zip"):
            return httpx.Response(200, content=package_zip(), headers={"content-type": "application/zip"})
        if path.endswith("/cancel") or path.endswith("/steer"):
            return _json({})
        return _json({"error": {"code": "not_found", "message": path}}, 404)

    # ---- consumer adapter --------------------------------------------------------------

    def _consumer(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path == "/v1/capabilities":
            return _json({"contract": "consumer-agent/v1", "provider": {"type": "agent-solution", "version": "0.9.0",
                                                                        "label": "消费"}, "features": []})
        if path == "/v1/health":
            return _json({"ok": True})
        if path == "/v1/runtime":
            return _json({"sandbox": self.sandbox, "model": {"name": "qwen-plus"}})
        if path == "/v1/runtime/model":
            return _json({})
        if path.startswith("/v1/packages/") and method == "PUT":
            self.consumer_puts.append(self._body(request))
            return _json({"ready": True})
        if path == "/v1/sessions" and method == "POST":
            self.consumer_sessions.append(self._body(request))
            return _json({"session_id": f"cs_{len(self.consumer_sessions)}"}, 201)
        if path.endswith("/runs") and method == "POST":
            self.consumer_runs.append(self._body(request))
            return _json({"run_id": f"cr_{len(self.consumer_runs)}"}, 201)
        if path.endswith("/events"):
            events = self.consumer_events
            if callable(events):
                events = events(self.consumer_runs[-1])
            return _sse_response(events, self._after(request))
        if path.endswith("/cancel") or "/interactions/" in path:
            return _json({})
        return _json({"error": {"code": "not_found", "message": path}}, 404)

    # ---- onto-data ----------------------------------------------------------------------

    def _data(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/mapping/needs"):
            asked = parse_qs(request.url.query.decode()).get("objects", [""])[0].split(",")
            missing = [] if self.mapped else asked
            return _json({"missing": missing, "connector": {"id": "con_000000000001", "name": "运行数据库",
                                                            "type": "postgresql"}})
        if path.endswith("/mapping/auto"):
            self.auto_jobs.append(self._body(request))
            return _json({"job_id": "job_1"}, 202)
        if path == "/v1/jobs/job_1/events":
            self.mapped = True
            return _sse_response([
                (1, "log", {"status": "ok", "text": "找到连接器 运行数据库", "result": "PostgreSQL"}),
                (2, "log", {"status": "ok", "text": "读表结构", "result": "12 张表"}),
                (3, "log", {"status": "ok", "text": "配置 补水泵 · 一次网 · 换热站", "result": "12 个属性"}),
                (4, "log", {"status": "ok", "text": "试查 makeup_flow · 3 号站 · 11-29", "result": "24 行"}),
                (5, "log", {"status": "warn", "text": "额定流量、补水量表的关联键没有把握", "result": "本题用不到"}),
                (6, "finished", {"summary": {"objects": 3, "pending": 2},
                                 "connector": {"id": "con_000000000001", "name": "运行数据库", "type": "postgresql"}}),
            ], 0)
        if path == "/v1/queries":
            request_id = parse_qs(request.url.query.decode()).get("request_id", [""])[0]
            return _json(query_log(request_id))
        if path == "/v1/connectors":
            return _json([{"id": "con_000000000001", "name": "运行数据库"},
                          {"id": "con_000000000002", "name": "管网图谱"}])
        return _json({"error": {"code": "not_found", "message": path}}, 404)

    # ---- kb-gateway -----------------------------------------------------------------------

    def _kbgw(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/kbs":
            kbs = [{"id": KB, "name": "换热站运维知识库"}, {"id": "kb_b"}, {"id": "kb_c"}, {"id": "kb_d"}]
            return _json({"items": kbs})
        if path == f"/v1/kbs/{KB}/documents":
            folder = parse_qs(request.url.query.decode()).get("folder", [""])[0]
            docs = [d for d in KB_DOCS if not folder or d["folder_path"].startswith(folder)]
            return _json({"items": docs, "total": len(docs)})
        if path.endswith("/file"):
            return httpx.Response(200, content=b"%PDF-1.4 synthetic", headers={"content-type": "application/pdf"})
        if path == "/v1/search":
            return _json({"query": self._body(request).get("query"), "items": self.search_hits})
        if path.startswith("/v1/documents/") and path.endswith("/chunks"):
            chunks = self.chunks.get(path.split("/")[3], [])
            return _json({"items": chunks, "total": len(chunks), "offset": 0})
        return _json({"error": {"code": "not_found", "message": path}}, 404)

    # ---- model, Swarm ----------------------------------------------------------------------

    def _llm(self, request: httpx.Request) -> httpx.Response:
        body = self._body(request)
        self.llm_calls.append(body)
        if not self.llm_replies:
            return _json({"error": "no reply"}, 500)
        reply = self.llm_replies.pop(0)
        return _json({"choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}]})

    def _swarm(self, request: httpx.Request) -> httpx.Response:
        body = self._body(request)
        self.tokens_issued.append({"body": body, "auth": request.headers.get("authorization")})
        if self.token_factory is None:
            return _json({"error": {"code": "forbidden"}}, 403)
        return _json({"token": self.token_factory(body)})
