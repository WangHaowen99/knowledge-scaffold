"""A stand-in for the agent-solution consumer backend (``common/knowledge-scaffold/consumer``, origin/main).

It reproduces the behaviour the adapter depends on, with the consumer's field names and status codes:
- bearer tokens checked on every request (the real one asks auth-server ``/userinfo``); ``POST /auth/login``
- workspaces (``X-Workspace-Id``; the owner may import and set data sources), import-zip with
  ``version_exists`` 409 and ``action=overwrite_matching``
- data source per (workspace, ontology) shared by all versions; ``/test`` probes the api_gateway URL
  (``v1/health`` then ``v1/catalog?profile=``)
- sessions locking the active version, pruning beyond 100 per user and workspace
- runs: ``Idempotency-Key``, ``SESSION_BUSY``, ``interaction_response`` checks, SSE frames
  ``id/event/data`` of ``PublicEvent.to_dict()``, ``after_seq`` resume, 410 ``EVENT_REPLAY_UNAVAILABLE``,
  persisted ``agent.v2`` copies in ``GET /agentic/sessions/{id}``
- tool events as ``agent/runtime/adapter.py`` publishes them (``input_preview``, ``output_preview``
  ≤4096 with ``output_ref``, ``output_projection``), the api_gateway query flow of
  ``api_gateway_search.py`` (a fresh ``request_<16 hex>`` per query that appears in no event)
- evidence lookup, tool outputs, ``/api/system-config``
Scenarios are coroutines that drive one run through a ``FakeRun``.
"""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import urljoin

import httpx
import yaml
from consumer_adapter.engine import dir_url
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

PREVIEW_LIMIT = 4096


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _error(code: str, detail: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"type": "async_run_error", "error_code": code, "detail": detail,
                                   "retriable": False}}, status_code=status)


@dataclass
class FakeRun:
    consumer: "FakeConsumer"
    run_id: str
    session_id: str
    workspace_id: str
    turn_id: int
    request: str
    arguments: dict
    interaction_response: dict | None
    events: list[dict] = field(default_factory=list)
    status: str = "running"
    finished: bool = False
    cancel_requested: bool = False
    outputs: dict[str, str] = field(default_factory=dict)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    tool_index: int = 0

    # ---- emitting -------------------------------------------------------------------------------

    def emit(self, event_type: str, payload: dict, status: str = "running") -> dict:
        event = {"schema_version": "1.0", "event_id": uuid.uuid4().hex, "run_id": self.run_id,
                 "session_id": self.session_id, "turn_id": self.turn_id, "seq": len(self.events) + 1,
                 "event_type": event_type, "status": status, "source": {"node": "agent_loop", "component": "tool"},
                 "payload": payload, "created_at": now_iso()}
        self.events.append(event)
        session = self.consumer.sessions.get(self.session_id)
        if session is not None:
            session["events"].append({"event": "agent.v2", "data": {
                "protocol": "agent-stream.v2", "event_id": event["event_id"], "seq": event["seq"],
                "ts": int(time.time() * 1000), "session_id": self.session_id, "run_id": self.run_id,
                "turn_id": self.turn_id, "type": event_type, "source": event["source"], "payload": payload}})
        self.changed.set()
        return event

    async def tick(self) -> None:
        await asyncio.sleep(0.01)

    async def tool(self, name: str, tool_input: dict, output: str, *, status: str = "completed",
                   projection: dict | None = None, progress: list[dict] | None = None) -> str:
        self.tool_index += 1
        call_id = f"call_{self.tool_index}"
        self.emit("tool.started", {"name": name, "tool_call_id": call_id, "iteration": 1, "caller": "main",
                                   "message": f"调用工具 {name}", "input_preview": tool_input})
        await self.tick()
        for item in progress or []:
            self.emit("tool.progress", {"tool_call_id": call_id, "tool_name": name, **item})
            await self.tick()
        self.finish_tool(name, call_id, output, status=status, projection=projection)
        await self.tick()
        return call_id

    def finish_tool(self, name: str, call_id: str, output: str, *, status: str = "completed",
                    projection: dict | None = None) -> None:
        truncated = len(output) > PREVIEW_LIMIT
        payload = {"name": name, "tool_call_id": call_id, "status": status, "elapsed_ms": 12, "iteration": 1,
                   "output_preview": output[:PREVIEW_LIMIT], "output_truncated": truncated,
                   "output_size": len(output.encode("utf-8"))}
        if truncated:
            ref = "out_" + uuid.uuid4().hex[:12]
            self.outputs[ref] = output
            payload["output_ref"] = ref
        if projection is not None:
            payload["output_projection"] = projection
        if status != "completed":
            payload["error"] = "工具失败"
        self.emit("tool.finished", payload)

    async def say(self, text: str) -> None:
        for start in range(0, len(text), 8):
            self.emit("token.delta", {"text": text[start:start + 8], "iteration": 1})
            await self.tick()

    def end(self, content: str, status: str = "completed", **extra: Any) -> None:
        self.status = status
        self.emit("turn.finished", {"status": status, "content": content, **extra}, status=status)
        self.finished = True
        self.consumer.sessions[self.session_id]["active_run_id"] = None
        self.changed.set()

    async def ask(self, kind: str, prompt: str, options: list[dict]) -> None:
        interaction_id = f"interaction_call_{self.tool_index + 1}"
        options = [{**option, "interaction_id": interaction_id, "type": kind} for option in options]
        interaction = {"id": interaction_id, "type": kind, "prompt": prompt, "options": options,
                       "tool_call_id": f"call_{self.tool_index + 1}"}
        self.emit("interaction.requested", {"interaction_id": interaction_id, "type": kind, "prompt": prompt,
                                            "options": [{"id": o["id"], "label": o["label"], "value": o["value"]}
                                                        for o in options]})
        self.consumer.sessions[self.session_id]["pending_interaction"] = interaction
        self.end(prompt, status="awaiting_input",
                 structured_content={"type": "user_interaction", "text": prompt, "options": options,
                                     "interaction": interaction})

    # ---- the api_gateway provider flow (api_gateway_search.py + providers/api_gateway.py) --------

    async def query_data(self, entity: str, query: str, *, retry_revision: bool = False) -> str:
        consumer = self.consumer
        source = consumer.data_sources.get((self.workspace_id, self.ontology_id))
        self.tool_index += 1
        call_id = f"call_{self.tool_index}"
        self.emit("tool.started", {"name": "business_data_search", "tool_call_id": call_id, "iteration": 1,
                                   "message": "调用工具 business_data_search",
                                   "input_preview": {"ontology_id": self.ontology_id, "entity": entity,
                                                     "query": query, "action": "query"}})
        progress_base = {"tool_name": "business_data_search", "tool_call_id": call_id, "entity": entity,
                         "query": query, "ontology_id": self.ontology_id, "database_provider": "api_gateway",
                         "stage": "business_query", "internal_request_id": "", "status": "running"}
        self.emit("tool.progress", {**progress_base, "message": "业务数据查询: 开始查询第三方业务数据 API",
                                    "progress": {"business_data_search_event": {
                                        "type": "start", "content": "开始查询第三方业务数据 API",
                                        "stage": "business_query"}}})
        config = source["config"] if source else {}
        base = dir_url(config.get("url", ""))
        headers = {"Authorization": f"Bearer {config.get('token', '')}"}
        attempts = 2 if retry_revision else 1
        result: dict = {}
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            catalog = (await client.get(urljoin(base, "v1/catalog"), params={"profile": config.get("profile")},
                                        headers=headers)).json()
            resource = next((r for r in catalog.get("resources", []) if r.get("id") == entity), None)
            operation = (resource or {}).get("operations", [{}])[0]
            for attempt in range(attempts):
                request_id = "request_{}".format(uuid.uuid4().hex[:16])
                self.emit("tool.progress", {**progress_base, "resource": entity, "operation": operation.get("id"),
                                            "message": f"业务数据查询: Provider计划：{entity} / {operation.get('id')}",
                                            "progress": {"business_data_search_event": {
                                                "type": "intermediate", "stage": "provider_plan",
                                                "content": f"Provider计划：{entity} / {operation.get('id')}",
                                                "resource": entity, "operation": operation.get("id"),
                                                "argument_names": [], "revision": catalog.get("revision")}}})
                revision = catalog.get("revision") if attempt == attempts - 1 else "stale"
                body = {"protocol_version": "1.0", "request_id": request_id, "profile": config.get("profile"),
                        "catalog_revision": revision, "resource": entity, "operation": operation.get("id"),
                        "arguments": {}, "page": {"limit": config.get("max_result_rows", 100), "cursor": None}}
                resp = await client.post(urljoin(base, "v1/query"), json=body,
                                         headers={**headers, "Idempotency-Key": request_id})
                result = resp.json()
        data = result.get("data") or {"schema": [], "rows": []}
        evidence_id = "ev_" + uuid.uuid4().hex[:20]
        output = {"success": result.get("status") == "succeeded", "provider": "api_gateway", "entity": entity,
                  "resource": entity, "operation": operation.get("id"), "data": data,
                  "row_count": len(data.get("rows") or []), "message": "查询成功",
                  "evidence_capability": "enabled", "runtime_evidence": {"evidence_id": evidence_id}}
        consumer.evidence[(self.workspace_id, evidence_id)] = {
            "contract": "EvidenceLookup/v1", "evidence_id": evidence_id, "kind": "provider_query",
            "status": "success", "summary": f"{entity} 返回 {output['row_count']} 行",
            "row_count": output["row_count"], "subject": {"ontology_id": self.ontology_id, "resource": "object",
                                                          "key": entity}}
        projection = {"success": True, "provider": "api_gateway", "entity": entity, "resource": entity,
                      "operation": operation.get("id"), "result_count": output["row_count"],
                      "evidence_receipts": [{"contract": "EvidenceReceipt/v1", "evidence_id": evidence_id}]}
        self.finish_tool("business_data_search", call_id, json.dumps(output, ensure_ascii=False),
                         projection=projection)
        await self.tick()
        return call_id

    @property
    def ontology_id(self) -> str:
        return self.consumer.sessions[self.session_id]["metadata"].get("selected_ontology_id", "")


Scenario = Callable[[FakeRun], Awaitable[None]]


async def demo_scenario(run: FakeRun) -> None:
    """Root → object → evidence search → business query → script (long output) → answer."""
    consumer = run.consumer
    if not run.ontology_id:
        await run.say("你好，")
        run.end("你好，有什么可以帮你？")
        return
    if run.interaction_response:
        await run.tool("ontology_context", {"ontology_id": run.ontology_id, "resource": "object", "key": "补水泵"},
                       "# 补水泵")
        await run.say("按你的选择，")
        run.end("按你的选择，补水泵 P-07 需要检修。")
        return
    if "追问" in run.request:
        await run.tool("ontology_context", {"ontology_id": run.ontology_id, "resource": "root"}, "# 根目录")
        await run.ask("single_choice", "按哪个站统计？", [
            {"id": "station_a", "label": "一号站", "value": "A"}, {"id": "station_b", "label": "二号站", "value": "B"}])
        return
    if "填写" in run.request:
        await run.ask("input", "请给出起始日期", [])
        return
    if "慢" in run.request:
        for _ in range(500):
            if run.cancel_requested:
                run.end("", status="cancelled", cancel_reason="user_requested")
                return
            await run.say("…")
            await asyncio.sleep(0.02)
        run.end("超时")
        return
    await run.tool("ontology_context", {"ontology_id": run.ontology_id, "resource": "root"}, "# 换热站运维本体")
    await run.tool("ontology_context", {"ontology_id": run.ontology_id, "resource": "object", "key": "补水泵"},
                   "# 补水泵")
    hit_id = "ont_ev_" + "a" * 20
    consumer.evidence[(run.workspace_id, hit_id)] = {
        "contract": "EvidenceLookup/v1", "evidence_id": hit_id, "kind": "ontology_evidence", "resource": "rule",
        "key": "补水量异常", "title": "补水量异常", "section": "判定", "content": "小时补水量超过阈值即为异常。",
        "source": {"path": "rules/补水量异常.md", "content_hash": "sha256:" + "0" * 64}}
    hits = [{"evidence_id": hit_id, "resource": "rule", "key": "补水量异常", "title": "补水量异常",
             "section": "判定", "snippet": "小时补水量超过阈值即为异常", "source_path": "rules/补水量异常.md"}]
    search_output = {"contract": "OntologyEvidenceSearch/v1", "success": True, "hits": hits}
    await run.tool("ontology_evidence_search", {"ontology_id": run.ontology_id, "query": "补水量异常"},
                   json.dumps(search_output, ensure_ascii=False),
                   projection={"contract": "OntologyEvidenceSearch/v1", "success": True, "hits": hits})
    await run.query_data("补水泵", "P-07 小时补水量", retry_revision="重试" in run.request)
    stdout = "检修建议：P-07 补水量偏高\n" + "x" * 5000
    await run.tool("execute_script", {"ontology_id": run.ontology_id, "operation_key": "补水量诊断",
                                      "arguments": {"pump": "P-07"}}, stdout)
    await run.say("P-07 的小时补水量偏高 [ctx:k1]。")
    run.end("P-07 的小时补水量偏高 [ctx:k1]。", usage={"input_tokens": 100, "output_tokens": 20})


class FakeConsumer:
    def __init__(self) -> None:
        self.app = FastAPI()
        self.users: dict[str, dict] = {}
        self.tokens: dict[str, str] = {}
        self.workspaces: dict[str, dict] = {}
        self.ontologies: dict[tuple[str, str], dict] = {}
        self.data_sources: dict[tuple[str, str], dict] = {}
        self.sessions: dict[str, dict] = {}
        self.runs: dict[str, FakeRun] = {}
        self.idempotency: dict[tuple[str, str], str] = {}
        self.evidence: dict[tuple[str, str], dict] = {}
        self.scenario: Scenario = demo_scenario
        self.replay_gone: set[str] = set()
        self.drop_stream_after: int | None = None
        self.requests: list[tuple[str, str, Any]] = []
        self.imports: list[tuple[str, str, str]] = []
        self.workspace_limit = 50
        self.session_limit = 100
        self.system_config = {"llm": {"model": "model-a", "base_url": "", "api_key": ""},
                              "llm_profiles": {"default_main_profile_ref": None, "profiles": []},
                              "agent": {"execute_script_timeout": 120}}
        self._tasks: set[asyncio.Task] = set()
        self._routes()

    def add_user(self, username: str, password: str, role: str = "user") -> None:
        self.users[username] = {"password": password, "role": role}

    def issue_token(self, username: str) -> str:
        token = "tok_" + secrets.token_urlsafe(16)
        self.tokens[token] = username
        self.users.setdefault(username, {"password": None, "role": "user"})
        return token

    # ---- helpers --------------------------------------------------------------------------------

    def _user(self, request: Request) -> str | None:
        header = request.headers.get("authorization") or ""
        token = header[7:] if header.lower().startswith("bearer ") else ""
        return self.tokens.get(token)

    def _workspace(self, request: Request, user: str) -> tuple[str | None, JSONResponse | None]:
        workspace_id = request.headers.get("x-workspace-id") or ""
        workspace = self.workspaces.get(workspace_id)
        if workspace is None:
            return None, JSONResponse({"detail": {"code": "WORKSPACE_NOT_FOUND"}}, status_code=404)
        if workspace["owner"] != user and self.users.get(user, {}).get("role") != "admin":
            return None, JSONResponse({"detail": "无权访问工作空间"}, status_code=403)
        return workspace_id, None

    def _start(self, run: FakeRun) -> None:
        task = asyncio.create_task(self._play(run))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _play(self, run: FakeRun) -> None:
        run.emit("run.started", {"status": "running"})
        run.emit("turn.started", {"turn_id": run.turn_id})
        try:
            await self.scenario(run)
        except Exception as exc:  # noqa: BLE001 - surface scenario bugs as a failed turn
            run.end("", status="failed", error={"error_code": "SCENARIO", "message": repr(exc)})
        if not run.finished:
            run.end("")

    # ---- routes ---------------------------------------------------------------------------------

    def _routes(self) -> None:  # noqa: C901 - one place for the whole fake surface
        app = self.app

        @app.middleware("http")
        async def log_requests(request: Request, call_next):
            self.requests.append((request.method, request.url.path, dict(request.headers)))
            return await call_next(request)

        @app.get("/health")
        async def health() -> dict:
            return {"status": "ok", "version": "fake-1"}

        @app.post("/auth/login")
        async def login(request: Request):
            body = await request.json()
            user = self.users.get(body.get("username"))
            if user is None or user["password"] != body.get("password"):
                return JSONResponse({"error": "Invalid credentials"}, status_code=401)
            return {"token": self.issue_token(body["username"]), "expires_in": 3600,
                    "user": {"username": body["username"], "role": user["role"]}}

        @app.post("/agentic/workspaces")
        async def create_workspace(request: Request):
            user = self._user(request)
            if user is None:
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            body = await request.json()
            workspace_id = body.get("id") or "ws-" + uuid.uuid4().hex[:8]
            if workspace_id in self.workspaces:
                return JSONResponse({"detail": f"工作空间 ID '{workspace_id}' 已存在"}, status_code=400)
            owned = sum(1 for w in self.workspaces.values() if w["owner"] == user)
            if owned >= self.workspace_limit:
                return JSONResponse({"detail": f"工作空间数量已达上限: {self.workspace_limit}"}, status_code=400)
            self.workspaces[workspace_id] = {"id": workspace_id, "owner": user, "name": body.get("name")}
            return JSONResponse(self.workspaces[workspace_id], status_code=201)

        @app.get("/agentic/workspaces/{workspace_id}")
        async def get_workspace(workspace_id: str, request: Request):
            user = self._user(request)
            workspace = self.workspaces.get(workspace_id)
            if user is None or workspace is None:
                return JSONResponse({"detail": "not found"}, status_code=404)
            if workspace["owner"] != user:
                return JSONResponse({"detail": "forbidden"}, status_code=403)
            return workspace

        @app.post("/agentic/ontologies/import-zip")
        async def import_zip(request: Request):
            user = self._user(request)
            if user is None:
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            workspace_id, failure = self._workspace(request, user)
            if failure:
                return failure
            form = await request.form()
            upload = form.get("file")
            content = await upload.read()
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                manifest = yaml.safe_load(archive.read("manifest.yaml"))
            ontology_id, version = str(manifest["id"]), str(manifest.get("version") or "1.0.0")
            action = str(form.get("action") or "")
            entry = self.ontologies.setdefault((workspace_id, ontology_id), {"versions": {}, "active": ""})
            if version in entry["versions"] and action not in ("overwrite_matching", "overwrite_version"):
                return JSONResponse({"error": f"本体 {ontology_id} 的版本 {version} 已存在",
                                     "requires_confirmation": True, "conflict_type": "version_exists",
                                     "ontology_id": ontology_id, "version": version}, status_code=409)
            entry["versions"][version] = content
            entry["active"] = version
            self.imports.append((workspace_id, ontology_id, version))
            return JSONResponse({"success": True, "created": len(entry["versions"]) == 1,
                                 "overwritten": action == "overwrite_matching", "ontology_id": ontology_id,
                                 "ontology_name": manifest.get("name"), "version": version,
                                 "active_version": version}, status_code=201)

        @app.put("/agentic/ontologies/{ontology_id}/data-source")
        async def put_data_source(ontology_id: str, request: Request):
            user = self._user(request)
            if user is None:
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            workspace_id, failure = self._workspace(request, user)
            if failure:
                return failure
            if (workspace_id, ontology_id) not in self.ontologies:
                return JSONResponse({"detail": "知识包不存在"}, status_code=400)
            body = await request.json()
            if body.get("mode", "direct_provider") != "direct_provider" or body.get("provider") != "api_gateway":
                return JSONResponse({"detail": "不支持的数据源连接模式"}, status_code=400)
            self.data_sources[(workspace_id, ontology_id)] = body
            return {"ontology_id": ontology_id, "configured": True}

        @app.post("/agentic/ontologies/{ontology_id}/data-source/test")
        async def test_data_source(ontology_id: str, request: Request):
            user = self._user(request)
            workspace_id, failure = self._workspace(request, user)
            if failure:
                return failure
            config = self.data_sources[(workspace_id, ontology_id)]["config"]
            base = dir_url(config["url"])
            headers = {"Authorization": f"Bearer {config.get('token', '')}"}
            async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                health_resp = await client.get(urljoin(base, "v1/health"), headers=headers)
                catalog = await client.get(urljoin(base, "v1/catalog"), params={"profile": config["profile"]},
                                           headers=headers)
            ok = health_resp.status_code < 400 and catalog.status_code < 400
            return {"success": ok, "message": "第三方数据 API Adapter 连接正常" if ok else "Adapter 健康检查失败",
                    "tested_at": now_iso()}

        @app.post("/agentic/sessions")
        async def create_session(request: Request):
            user = self._user(request)
            if user is None:
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            workspace_id, failure = self._workspace(request, user)
            if failure:
                return failure
            body = await request.json()
            metadata = {"agent_mode": "quick"}
            selected = body.get("selected_ontology_id")
            if selected:
                entry = self.ontologies.get((workspace_id, selected))
                if entry is None:
                    return JSONResponse({"detail": f"知识包不存在: {selected}"}, status_code=400)
                metadata.update({"selected_ontology_id": selected, "selected_ontology_version": entry["active"]})
            session_id = "sess_" + uuid.uuid4().hex[:12]
            self.sessions[session_id] = {"id": session_id, "title": body.get("title"), "workspace": workspace_id,
                                         "owner": user, "metadata": metadata, "events": [], "turns": 0,
                                         "active_run_id": None, "pending_interaction": None,
                                         "created": time.time()}
            mine = [s for s in self.sessions.values() if s["workspace"] == workspace_id and s["owner"] == user]
            for old in sorted(mine, key=lambda s: s["created"])[: max(0, len(mine) - self.session_limit)]:
                self.sessions.pop(old["id"], None)
            created = self.sessions[session_id]
            view = {"id": session_id, "title": created.get("title"), "metadata": created.get("metadata")}
            return JSONResponse(view, status_code=201)

        @app.get("/agentic/sessions/{session_id}")
        async def get_session(session_id: str, request: Request):
            user = self._user(request)
            session = self.sessions.get(session_id)
            if user is None or session is None or session["owner"] != user:
                return JSONResponse({"error": "Session not found"}, status_code=404)
            return {"id": session_id, "metadata": session["metadata"], "messages": [], "events": session["events"],
                    "active_run_id": session["active_run_id"]}

        @app.delete("/agentic/sessions/{session_id}")
        async def delete_session(session_id: str, request: Request):
            user = self._user(request)
            session = self.sessions.get(session_id)
            if user is None or session is None or session["owner"] != user:
                return JSONResponse({"error": "Session not found"}, status_code=404)
            if session["active_run_id"]:
                return JSONResponse({"error": "Session has an inflight Run", "error_code": "SESSION_RUN_ACTIVE"},
                                    status_code=409)
            self.sessions.pop(session_id)
            return {"success": True}

        @app.post("/agentic/sessions/{session_id}/interactions/{interaction_id}/cancel")
        async def cancel_interaction(session_id: str, interaction_id: str, request: Request):
            if not request.headers.get("idempotency-key"):
                return JSONResponse({"error": "Idempotency-Key is required", "error_code": "INVALID_ARGUMENT"},
                                    status_code=400)
            session = self.sessions.get(session_id)
            pending = (session or {}).get("pending_interaction") or {}
            if pending.get("id") != interaction_id:
                return JSONResponse({"error": "not found", "error_code": "INTERACTION_NOT_FOUND"}, status_code=404)
            session["pending_interaction"] = None
            return {"status": "cancelled", "interaction_id": interaction_id}

        @app.post("/agentic/runs")
        async def create_run(request: Request):
            user = self._user(request)
            if user is None:
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            workspace_id, failure = self._workspace(request, user)
            if failure:
                return failure
            key = request.headers.get("idempotency-key") or ""
            if not key:
                return _error("INVALID_ARGUMENT", "Idempotency-Key is required", 400)
            body = await request.json()
            session = self.sessions.get(body.get("session_id"))
            if session is None or session["owner"] != user:
                return _error("INVALID_ARGUMENT", "session not found", 400)
            known = self.idempotency.get((body["session_id"], key))
            if known:
                return JSONResponse({"run_id": known, "created": False, "status": "running"}, status_code=200)
            if session["active_run_id"]:
                return _error("SESSION_BUSY", "session busy", 409)
            problem = self._check_interaction(session, body.get("interaction_response"))
            if problem:
                return _error("INTERACTION_CONFLICT", problem, 409)
            arguments = body.get("arguments") or {}
            locked = session["metadata"].get("selected_ontology_version")
            wanted = arguments.get("selected_ontology_version")
            if locked and wanted and wanted != locked:
                return _error("INVALID_ARGUMENT", f"selected_ontology_version is locked for this session: {locked}",
                              400)
            session["turns"] += 1
            session["pending_interaction"] = None
            run = FakeRun(self, "run_" + uuid.uuid4().hex[:12], body["session_id"], workspace_id, session["turns"],
                          str(body.get("request") or ""), arguments, body.get("interaction_response"))
            self.runs[run.run_id] = run
            self.idempotency[(body["session_id"], key)] = run.run_id
            session["active_run_id"] = run.run_id
            self._start(run)
            return JSONResponse({"run_id": run.run_id, "session_id": run.session_id, "turn_id": run.turn_id,
                                 "status": "queued", "created": True,
                                 "links": {"events": f"/agentic/runs/{run.run_id}/events"}}, status_code=202)

        @app.get("/agentic/runs/{run_id}/events")
        async def run_events(run_id: str, request: Request):
            user = self._user(request)
            run = self.runs.get(run_id)
            if user is None or run is None:
                return _error("RUN_NOT_FOUND", "Run not found", 404)
            if run_id in self.replay_gone:
                return JSONResponse({"error": {"type": "async_run_error", "error_code": "EVENT_REPLAY_UNAVAILABLE",
                                               "detail": "Run event replay is unavailable after service restart",
                                               "retriable": False}, "run_id": run_id, "status": run.status},
                                    status_code=410)
            cursor = int(request.query_params.get("after_seq") or request.headers.get("last-event-id") or 0)
            drop_after = self.drop_stream_after
            self.drop_stream_after = None
            return StreamingResponse(self._stream(run, cursor, drop_after), media_type="text/event-stream")

        @app.post("/agentic/runs/{run_id}/cancel")
        async def cancel_run(run_id: str, request: Request):
            run = self.runs.get(run_id)
            if run is None:
                return _error("RUN_NOT_FOUND", "Run not found", 404)
            run.cancel_requested = True
            return {"run_id": run_id, "status": run.status}

        @app.get("/agentic/sessions/{session_id}/runs/{run_id}/tool-outputs/{output_ref}")
        async def tool_output(session_id: str, run_id: str, output_ref: str, request: Request):
            user = self._user(request)
            run = self.runs.get(run_id)
            known = run is not None and run.session_id == session_id and output_ref in run.outputs
            if user is None or not known:
                return JSONResponse({"error": "Tool output not found"}, status_code=404)
            return PlainTextResponse(run.outputs[output_ref], headers={"X-Tool-Output-Ref": output_ref})

        @app.get("/agentic/evidence/{evidence_id}")
        async def evidence(evidence_id: str, request: Request):
            user = self._user(request)
            workspace_id, failure = self._workspace(request, user)
            if failure:
                return failure
            found = self.evidence.get((workspace_id, evidence_id))
            if found is None:
                return JSONResponse({"error": {"code": "EVIDENCE_NOT_FOUND", "message": "未找到该证据。"}},
                                    status_code=404)
            return found

        @app.get("/api/system-config")
        async def system_config(request: Request):
            if self._user(request) is None:
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            return self.system_config

        @app.patch("/api/system-config")
        async def patch_system_config(request: Request):
            user = self._user(request)
            if user is None or self.users.get(user, {}).get("role") != "admin":
                return JSONResponse({"detail": "需要管理员权限"}, status_code=403)
            body = await request.json()
            self.system_config[body["section"]].update(body["data"])
            return {"section": body["section"], "config": self.system_config[body["section"]]}

    @staticmethod
    def _check_interaction(session: dict, response: dict | None) -> str:
        """``execution_store._validate_interaction_response`` in short."""
        pending = session.get("pending_interaction")
        if pending is None:
            return "session has no pending interaction" if response else ""
        if response is None:
            return "session is awaiting an interaction response"
        if response.get("interaction_id") != pending["id"]:
            return "interaction_id does not match the pending interaction"
        if response.get("type", pending["type"]) != pending["type"]:
            return "interaction type does not match the pending interaction"
        if pending["type"] == "input":
            return "" if str(response.get("value") or "").strip() else "input interaction requires a JSON value"
        option_ids = {o["id"] for o in pending["options"]}
        return "" if response.get("option_id") in option_ids else "selected option is not part of the interaction"

    async def _stream(self, run: FakeRun, cursor: int, drop_after: int | None):
        yield "retry: 2000\n\n"
        sent = 0
        while True:
            pending = [e for e in run.events if e["seq"] > cursor]
            for event in pending:
                cursor = event["seq"]
                yield f"id: {event['seq']}\nevent: {event['event_type']}\ndata: " \
                      f"{json.dumps(event, ensure_ascii=False)}\n\n"
                sent += 1
                if drop_after is not None and sent >= drop_after:
                    return
            if run.finished and cursor >= len(run.events):
                return
            run.changed.clear()
            try:
                await asyncio.wait_for(run.changed.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                yield f": heartbeat {json.dumps({'run_id': run.run_id, 'last_seq': cursor})}\n\n"
