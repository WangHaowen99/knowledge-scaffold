"""A fake of knowledge-scaffold's evaluation service.

It has the request and response shapes of ``eval-service/evaluation/api.py`` for the routes onto-hub uses. All
identities and data are synthetic.

Records are private to the user whose auth-server token made them, as in the real service. A run follows the
``plan`` it was created with: it answers ``polls`` status reads before it stops, then fills every case with the
planned verdict; the attribution (``suggestions.md``) is ready ``suggestions_polls`` reads later. A run whose
current login has expired stops as ``waiting_auth`` until a new login is handed to it.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

PREFIX = "/evaluation/api"
ACTIVE = ("queued", "preparing", "running", "cancelling")
GATEWAY_KEYS = {"url", "profile", "token", "evaluation_workspace_id"}


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass
class Plan:
    verdicts: list[str] = field(default_factory=lambda: ["pass"])
    polls: int = 2
    status: str = "completed"
    suggestions: str = ""
    suggestions_polls: int = 1
    # the first drafting fails with this message (the real service writes a login hint when the login expired)
    suggestions_failure: str = ""
    # at this status read the run stops as interrupted once (a dependency failed)
    interrupt_at: int = 0


class FakeAuth:
    """auth-server's view of issued tokens: who they are for and when they expire."""

    def __init__(self, clock) -> None:
        self.clock = clock
        self.tokens: dict[str, tuple[str, float]] = {}

    def issue(self, user: str, lifetime: float) -> str:
        token = f"ks.{user}.{secrets.token_hex(4)}"
        self.tokens[token] = (user, self.clock() + lifetime)
        return token

    def user_of(self, token: str) -> str | None:
        found = self.tokens.get(token)
        if found is None or found[1] <= self.clock():
            return None
        return found[0]


def _score(counts: dict[str, int]) -> int | None:
    valid = counts["pass"] + counts["partial"] + counts["fail"]
    return round((counts["pass"] + counts["partial"] * 0.5) * 100 / valid) if valid else None


def _filled(case: dict[str, Any], verdict: str, index: int) -> dict[str, Any]:
    case = dict(case)
    if verdict in ("pass", "partial", "fail"):
        case.update(status="settled", answer=f"合成回答 {index + 1}",
                    judgement={"verdict": verdict, "reason": f"合成判分理由 {index + 1}"})
    elif verdict == "manual":
        case.update(status="manual", answer=f"合成回答 {index + 1}",
                    execution_verification={"status": "unverifiable", "reason": "无参考答案，待人工判定"})
    else:
        case.update(status="execution_error", error={"code": "remote_timeout", "message": "合成：消费服务超时"})
    return case


class FakeEvalService:
    def __init__(self, auth: FakeAuth) -> None:
        self.auth = auth
        self.records: dict[str, dict[str, Any]] = {}
        self.request_ids: dict[tuple[str, str, str], str] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.releases: set[tuple[str, str]] = set()
        self.plan = Plan()
        self.pushes: list[tuple[str, str]] = []
        self.regenerations = 0
        self.preparations: list[dict[str, Any]] = []
        self.refuse_sets = False
        self.app = self._build()

    # ---- helpers ----

    def owner(self, request: Request) -> str:
        header = request.headers.get("authorization", "")
        user = self.auth.user_of(header[7:]) if header.startswith("Bearer ") else None
        if user is None:
            raise Refused(401, "unauthenticated", "请登录")
        return user

    def record(self, owner: str, kind: str, rid: str) -> dict[str, Any]:
        found = self.records.get(rid)
        if found is None or found["owner"] != owner or found["kind"] != kind:
            raise Refused(404, "not_found", "记录不存在或无权访问")
        return found

    def create(self, owner: str, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        rid = secrets.token_hex(16)
        self.records[rid] = {"id": rid, "owner": owner, "kind": kind, "revision": 1, "body": body}
        return self.records[rid]

    def save(self, found: dict[str, Any], body: dict[str, Any], revision: Any) -> dict[str, Any]:
        if revision != found["revision"]:
            raise Refused(409, "revision_conflict", "记录已变更，请刷新")
        found.update(revision=found["revision"] + 1, body=body)
        return found

    def of_owner(self, owner: str, kind: str) -> list[dict[str, Any]]:
        return [r for r in self.records.values() if (r["owner"], r["kind"]) == (owner, kind)]

    def eval_set_body(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.refuse_sets:
            raise Refused(422, "case_invalid", "用例问题格式无效")
        cases = body.get("cases")
        if not isinstance(cases, list) or not 0 < len(cases) <= 500:
            raise Refused(422, "case_limit", "用例数须为 1–500")
        normalized = []
        for index, case in enumerate(cases):
            normalized.append({"question": case["question"], "reference": case.get("reference", ""), "id": str(index)})
        return {"name": body["name"], "cases": normalized}

    def source_body(self, body: dict[str, Any]) -> dict[str, Any]:
        connection = body.get("connection") or {}
        if body.get("provider") != "api_gateway" or body.get("mode") != "connection":
            raise Refused(422, "provider_invalid", "不支持的数据源")
        if set(connection) != GATEWAY_KEYS:
            raise Refused(422, "connection_invalid", "连接配置包含不支持的字段")
        return {"name": body["name"], "mode": "connection", "provider": "api_gateway", "connection": connection}

    def source_view(self, found: dict[str, Any]) -> dict[str, Any]:
        connection = found["body"]["connection"]
        view = {k: v for k, v in connection.items() if k != "token"}
        return {"id": found["id"], "revision": found["revision"], "name": found["body"]["name"], "mode": "connection",
                "provider": "api_gateway", "connection_view": view, "secret_configured": bool(connection["token"])}

    def idempotent(self, owner: str, kind: str, request_id: str) -> dict[str, Any] | None:
        rid = self.request_ids.get((owner, kind, request_id))
        return self.records[rid] if rid else None

    # ---- runs ----

    def advance(self, run: dict[str, Any]) -> None:
        run["polls"] += 1
        plan: Plan = run["plan"]
        run["history"].append(run["status"])
        if run["status"] in ACTIVE and self.auth.user_of(run["login"]) is None:
            run.update(status="waiting_auth", error={"code": "login_expired", "message": "登录凭证已过期"})
            return
        if run["status"] in ACTIVE and run["polls"] == plan.interrupt_at:
            run.update(status="interrupted", error={"code": "dependency_unavailable", "message": "依赖服务不可用"})
            return
        if run["status"] in ACTIVE:
            run["status"] = "running"
            run["active_polls"] += 1
            if run["active_polls"] >= plan.polls:
                self.stop(run)
            return
        self.draft(run)

    def stop(self, run: dict[str, Any]) -> None:
        plan: Plan = run["plan"]
        verdicts = (plan.verdicts * len(run["cases"]))[:len(run["cases"])]
        run["cases"] = [_filled(case, verdict, i) for i, (case, verdict) in enumerate(zip(run["cases"], verdicts))]
        run["status"] = plan.status
        failing = any(v in ("fail", "partial", "error") for v in verdicts)
        run["artifacts"] = {"status": "generating" if failing else "ready", "report": "ready",
                            "suggestions": "generating" if failing else "ready", "suggestions_error": None}
        run["suggestion_polls"] = 0

    def draft(self, run: dict[str, Any]) -> None:
        artifacts = run.get("artifacts") or {}
        if artifacts.get("suggestions") != "generating":
            return
        run["suggestion_polls"] += 1
        if run["suggestion_polls"] < run["plan"].suggestions_polls:
            return
        if run["plan"].suggestions_failure and not run.get("failed_once"):
            run["failed_once"] = True
            artifacts.update(status="failed", suggestions="failed", suggestions_error=run["plan"].suggestions_failure)
            return
        artifacts.update(status="ready", suggestions="ready", suggestions_error=None)

    def run_view(self, run: dict[str, Any]) -> dict[str, Any]:
        counts = dict.fromkeys(("pass", "partial", "fail", "manual"), 0)
        for case in run["cases"]:
            verdict = (case.get("judgement") or {}).get("verdict")
            if verdict in counts:
                counts[verdict] += 1
            elif case.get("status") == "manual":
                counts["manual"] += 1
        return {"id": run["id"], "status": run["status"], "eval_set_id": run["eval_set_id"],
                "case_revision": run["case_revision"], "error": run.get("error"), "artifacts": run.get("artifacts"),
                "summary": {"planned": len(run["cases"]), "counts": counts, "score": _score(counts)}}

    def run_of(self, owner: str, rid: str) -> dict[str, Any]:
        run = self.runs.get(rid)
        if run is None or run["owner"] != owner:
            raise Refused(404, "not_found", "记录不存在或无权访问")
        return run

    # ---- the app ----

    def _build(self) -> FastAPI:
        app = FastAPI()

        @app.exception_handler(Refused)
        async def refused(_: Request, exc: Refused) -> JSONResponse:
            return JSONResponse({"code": exc.code, "message": exc.message, "phase": "input",
                                 "retryable": False}, status_code=exc.status)

        @app.post(f"{PREFIX}/eval-sets")
        async def create_set(request: Request, body: dict) -> dict:
            found = self.create(self.owner(request), "eval-sets", self.eval_set_body(body))
            return {"id": found["id"], "revision": 1, "name": body["name"], "case_count": len(body["cases"])}

        @app.get(f"{PREFIX}/eval-sets/{{rid}}")
        async def get_set(request: Request, rid: str) -> dict:
            found = self.record(self.owner(request), "eval-sets", rid)
            return {"id": rid, "revision": found["revision"], **found["body"]}

        @app.put(f"{PREFIX}/eval-sets/{{rid}}")
        async def put_set(request: Request, rid: str, body: dict) -> dict:
            found = self.record(self.owner(request), "eval-sets", rid)
            self.save(found, self.eval_set_body(body), body.get("revision"))
            return {"id": rid, "revision": found["revision"], "name": body["name"], "case_count": len(body["cases"])}

        @app.post(f"{PREFIX}/data-sources")
        async def create_source(request: Request, body: dict) -> dict:
            found = self.create(self.owner(request), "data-sources", self.source_body(body))
            return {"id": found["id"], "revision": 1, "name": body["name"]}

        @app.get(f"{PREFIX}/data-sources/{{rid}}")
        async def get_source(request: Request, rid: str) -> dict:
            return self.source_view(self.record(self.owner(request), "data-sources", rid))

        @app.put(f"{PREFIX}/data-sources/{{rid}}")
        async def put_source(request: Request, rid: str, body: dict) -> dict:
            found = self.record(self.owner(request), "data-sources", rid)
            self.save(found, self.source_body(body), body.get("revision"))
            return {"id": rid, "revision": found["revision"]}

        @app.post(f"{PREFIX}/package-preparations")
        async def prepare(request: Request, body: dict) -> dict:
            owner = self.owner(request)
            earlier = self.idempotent(owner, "preparations", body["request_id"])
            if earlier:
                return {"id": earlier["id"], "status": "ready", "mapping": False, "changed": False}
            ref = body["package_ref"]
            if (ref["ontology_id"], ref["release_id"]) not in self.releases:
                raise Refused(404, "dependency_rejected", "依赖服务拒绝请求")
            source = self.record(owner, "data-sources", body["data_source_id"])
            if not source["body"]["connection"].get("evaluation_workspace_id"):
                raise Refused(422, "scope_required", "请填写评测工作空间 ID")
            found = self.create(owner, "preparations", {"package_ref": ref, "source": source["body"]})
            self.request_ids[(owner, "preparations", body["request_id"])] = found["id"]
            self.preparations.append({"owner": owner, **body, "connection": dict(source["body"]["connection"])})
            return {"id": found["id"], "status": "ready", "mapping": False, "changed": False}

        @app.post(f"{PREFIX}/runs", status_code=202)
        async def start(request: Request, body: dict) -> dict:
            owner = self.owner(request)
            earlier = self.request_ids.get((owner, "runs", body["request_id"]))
            if earlier:
                return {"id": earlier, "status": self.runs[earlier]["status"]}
            self.record(owner, "preparations", body["preparation_id"])
            eval_set = self.record(owner, "eval-sets", body["eval_set_id"])
            if body.get("eval_set_revision") not in (None, eval_set["revision"]):
                raise Refused(409, "revision_conflict", "评测集已变更")
            if any(r["owner"] == owner and r["status"] in ACTIVE for r in self.runs.values()):
                raise Refused(409, "evaluation_busy", "已有活动评测，请先查看或停止当前任务")
            rid = secrets.token_hex(16)
            header = request.headers["authorization"]
            self.runs[rid] = {"id": rid, "owner": owner, "status": "queued", "eval_set_id": eval_set["id"],
                              "case_revision": eval_set["revision"], "polls": 0, "active_polls": 0,
                              "cases": [dict(c, status="pending") for c in eval_set["body"]["cases"]],
                              "plan": self.plan, "login": header[7:], "concurrency": body.get("concurrency"),
                              "history": []}
            self.request_ids[(owner, "runs", body["request_id"])] = rid
            return {"id": rid, "status": "queued"}

        @app.get(f"{PREFIX}/runs/{{rid}}")
        async def get_run(request: Request, rid: str) -> dict:
            run = self.run_of(self.owner(request), rid)
            self.advance(run)
            return self.run_view(run)

        @app.get(f"{PREFIX}/runs/{{rid}}/results/{{index}}/answer")
        async def answer(request: Request, rid: str, index: int) -> dict:
            run = self.run_of(self.owner(request), rid)
            if not 0 <= index < len(run["cases"]):
                raise Refused(404, "not_found", "用例不存在")
            return run["cases"][index]

        @app.post(f"{PREFIX}/runs/{{rid}}/credentials")
        async def credentials(request: Request, rid: str) -> dict:
            run = self.run_of(self.owner(request), rid)
            if run["status"] in ("completed", "cancelled", "failed"):
                raise Refused(409, "run_state", "此任务当前无需恢复")
            token = request.headers["authorization"][7:]
            self.pushes.append((rid, token))
            run["login"] = token
            if run["status"] in ("waiting_auth", "interrupted"):
                run.update(status="preparing", error=None)
            return {"id": rid, "status": run["status"]}

        @app.get(f"{PREFIX}/runs/{{rid}}/artifacts/{{name}}")
        async def artifact(request: Request, rid: str, name: str) -> PlainTextResponse:
            run = self.run_of(self.owner(request), rid)
            if name != "suggestions.md" or (run.get("artifacts") or {}).get("suggestions") != "ready":
                raise Refused(404, "artifact_not_ready", "评测报告或优化建议尚未生成")
            return PlainTextResponse(run["plan"].suggestions, media_type="text/markdown")

        @app.post(f"{PREFIX}/runs/{{rid}}/artifacts/regenerate")
        async def regenerate(request: Request, rid: str) -> dict:
            run = self.run_of(self.owner(request), rid)
            self.regenerations += 1
            run["artifacts"].update(status="generating", suggestions="generating", suggestions_error=None)
            run["suggestion_polls"] = 0
            return run["artifacts"]

        return app
