"""``Evaluations``: question sets, starting and following evaluations, result snapshots, failures, optimization.

One evaluation goes like this:

1. ``start`` checks what can be checked at once (configuration, the user's delegation, the version, the
   question set, no other open evaluation of this user, the token exchange) and records the evaluation as
   ``queued``.
2. A background task, as the user who started it, copies the question set and an ``api_gateway`` data source
   into the evaluation service (records there are private to one user), has it prepare the version (fetched
   from onto-hub's Hub-compatible API, ``{ontology_id: <package>, release_id: <version>, package_digest}``;
   a mapping revision is evaluated as itself) and starts the run.
3. While the run lasts the task renews the delegation at Swarm and, when the auth-server token has less than
   ``renew_below_s`` left, exchanges it again and hands it to the run (``POST /runs/{id}/credentials``).
4. When the run stops the task stores the snapshot: the report score, counts and every case (question,
   reference, answer excerpt, verdict, reason). The evaluation is then readable by every package member.
5. It then waits for the evaluation service's failure attribution (``suggestions.md``) and stores its rows.

A restart loses the tasks and the tokens (they are never written to disk). An evaluation whose task is gone
resumes the next time the user who started it lists the version's evaluations with a delegation.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable

from onto_kit.caller import Caller
from onto_kit.delegation import Delegation
from onto_kit.errors import ApiError
from onto_kit.exchange import ExchangedToken

from . import cases as case_sets
from . import results as res
from .client import EvalServiceClient
from .config import EvalConfig
from .credentials import Credentials
from .ports import EvaluationRegistry, EvaluationWorkspaces, PackageRefs
from .store import EvalStore

logger = logging.getLogger(__name__)

EVENT = "evaluation.updated"
FINISHED = ("completed", "cancelled", "failed")
# runs of the evaluation service that stopped and need a login (or a dependency) before they go on
STALLED = ("waiting_auth", "interrupted")
RESUMES = 3
# suggestions that failed for an expired login are asked for again at most this often
REGENERATIONS = 2
FETCH_CONCURRENCY = 4
# a new token is handed to a run at most this often, whatever the token lifetime
MIN_PUSH_INTERVAL_S = 60.0
RSI_NAME_CHARS = 100
REMOTE_NAME_CHARS = 128
# attribution codes and where their failed cases go (contract ontology-package/v1 §9)
TO_MODELING, TO_MAPPING, TO_CASE_FIX, TO_RETEST = ("A", "B"), "C", "D", "E"
TODO_KINDS = {"mapping": ("eval_mapping", "datasource"), "case_fix": ("eval_case_fix", "settings")}


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def failed_count(summary: dict[str, Any]) -> int:
    """Failed questions as the package page shows them: judged wrong, or no usable answer."""
    return int(summary.get("fail") or 0) + int(summary.get("error") or 0)


def _case_brief(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item[key] for key in ("case_id", "question", "expected", "actual", "reason")}


def _attribution_view(row: dict[str, Any]) -> dict[str, Any]:
    return {"code": row["code"], "label": row["label"], "evidence": row["evidence"],
            "suggestion": row["suggestion"], "targets": row["targets"]}


@dataclass
class _Login:
    """The live identity of one evaluation's task: never stored."""

    delegation: Delegation
    token: ExchangedToken | None = None
    exchanged_at: float = 0.0


class Evaluations:
    def __init__(self, *, registry: EvaluationRegistry, store: EvalStore, config: EvalConfig,
                 client: EvalServiceClient | None, credentials: Credentials | None,
                 workspaces: EvaluationWorkspaces | None, packages: PackageRefs | None,
                 clock: Callable[[], float] = time.time, sleep=asyncio.sleep) -> None:
        self.registry = registry
        self.packages = packages
        self.store = store
        self.config = config
        self.client = client
        self.credentials = credentials
        self.workspaces = workspaces
        self._clock = clock
        self._sleep = sleep
        self._tasks: dict[str, asyncio.Task] = {}
        self._start_lock = asyncio.Lock()
        self._route_locks: dict[str, asyncio.Lock] = {}

    # ---------- helpers ----------

    def _now(self) -> str:
        return dt.datetime.fromtimestamp(self._clock(), dt.timezone.utc).isoformat(timespec="seconds")

    def _require_enabled(self) -> None:
        missing = self.config.missing()
        if missing:
            raise ApiError("unavailable", "评测服务没有接好，缺配置：" + "、".join(missing))
        parts = (self.client, self.credentials, self.workspaces, self.packages)
        if any(part is None for part in parts):
            raise ApiError("unavailable", "评测服务没有接好")

    async def _publish(self, row: dict[str, Any]) -> None:
        summary = row.get("summary") or {}
        data = {"evaluation_id": row["id"], "version": row["version"], "state": row["state"],
                "score": summary.get("score")}
        try:
            await self.registry.publish_event(EVENT, row["package_id"], data)
        except Exception:  # noqa: BLE001 - an event that cannot be sent must not stop the evaluation
            logger.warning("could not publish %s for %s", EVENT, row["id"], exc_info=True)

    async def _update(self, evaluation_id: str, **values: Any) -> dict[str, Any]:
        self.store.update_evaluation(evaluation_id, updated_at=self._now(), **values)
        row = self.store.evaluation(evaluation_id)
        if "state" in values or "summary" in values:
            await self._publish(row)
        return row

    # ---------- settings: the package's question set ----------

    def settings_view(self, package_id: str) -> dict[str, Any]:
        """The ``eval`` part of ``GET /v1/packages/{pid}/settings``: ``{set_id, cases, auto_before_publish}``."""
        settings = self.store.settings(package_id)
        eval_set = self.store.eval_set(settings["set_id"]) if settings["set_id"] else None
        return {"set_id": eval_set["id"] if eval_set else None,
                "cases": len(eval_set["cases"]) if eval_set else 0,
                "auto_before_publish": bool(settings["auto_before_publish"])}

    async def update_settings(self, package_id: str, body: Any, caller: Caller) -> dict[str, Any]:
        """The ``eval`` part of ``PUT /v1/packages/{pid}/settings`` (the route checks ``manage``).

        ``{auto_before_publish?: bool, import?: <question set>, set_id?: null}``: ``import`` replaces the
        package's question set (same ``set_id``, revision plus one when the questions changed); ``set_id:
        null`` drops it; ``cases`` (a number, as read) is ignored."""
        if not isinstance(body, dict):
            raise ApiError("bad_request", "eval 要是对象")
        unknown = set(body) - {"set_id", "cases", "auto_before_publish", "import"}
        if unknown:
            raise ApiError("bad_request", f"eval 里不认识的字段：{'、'.join(sorted(unknown))}")
        settings = self.store.settings(package_id)
        set_id, auto = settings["set_id"], bool(settings["auto_before_publish"])
        if "auto_before_publish" in body:
            if not isinstance(body["auto_before_publish"], bool):
                raise ApiError("bad_request", "auto_before_publish 要是 true 或 false")
            auto = body["auto_before_publish"]
        if "set_id" in body and body["set_id"] != set_id:
            if body["set_id"] is not None:
                raise ApiError("bad_request", "set_id 只能置空；换题集请用 import 导入")
            set_id = None
        if body.get("import") is not None:
            set_id = await self._import_set(package_id, set_id, body["import"], caller)
        self.store.save_settings(package_id, set_id=set_id, auto_before_publish=auto)
        return self.settings_view(package_id)

    async def _import_set(self, package_id: str, current_id: str | None, raw: Any, caller: Caller) -> str:
        name, cases = case_sets.parse_import(raw)
        digest = case_sets.digest(cases)
        current = self.store.eval_set(current_id) if current_id else None
        if current is not None and current["package_id"] != package_id:
            current = None
        if current is not None and (current["digest"], current["name"]) == (digest, name):
            return current["id"]
        row = {"id": current["id"] if current else new_id("es"), "package_id": package_id, "name": name,
               "revision": current["revision"] + 1 if current else 1, "digest": digest, "cases": cases,
               "updated_at": self._now(), "updated_by": caller.user or caller.key}
        await self._push_on_import(row, caller)
        self.store.save_set(row)
        return row["id"]

    async def _push_on_import(self, row: dict[str, Any], caller: Caller) -> None:
        """Create or update the importing user's copy at once, so the evaluation service checks the set now.

        Its refusal of the content refuses the import; when it cannot be reached the copy is made when an
        evaluation starts."""
        delegation = caller.delegation
        if delegation is None or not delegation.token or self.config.missing():
            return
        try:
            login = await self.credentials.token(delegation)
            await self._ensure_remote_set(login.access_token, row, delegation)
        except ApiError as exc:
            if exc.code == "bad_request":
                raise
            logger.warning("question set %s not copied to the evaluation service yet: %s", row["id"], exc.message)

    async def _ensure_remote_set(self, token: str, row: dict[str, Any], delegation: Delegation) -> tuple[str, int]:
        """This user's copy of the set at the evaluation service: ``(remote id, remote revision)``."""
        tenant, user = delegation.tenant, delegation.user
        mirror = self.store.remote_set(row["id"], tenant, user)
        name = res.clip(f"{row['name']}（kb-suite {row['package_id']}）", REMOTE_NAME_CHARS)
        body = case_sets.remote_cases(row["cases"])
        current = None
        if mirror is not None:
            current = await self._existing(self.client.get_eval_set(token, mirror["remote_id"]))
        if current is not None:
            unchanged = mirror["digest"] == row["digest"] and current.get("revision") == mirror["remote_revision"]
            if unchanged:
                return mirror["remote_id"], mirror["remote_revision"]
            updated = await self.client.update_eval_set(token, mirror["remote_id"], revision=int(current["revision"]),
                                                        name=name, cases=body)
            remote_id, revision = mirror["remote_id"], int(updated["revision"])
        else:
            created = await self.client.create_eval_set(token, name=name, cases=body)
            remote_id, revision = str(created["id"]), int(created["revision"])
        self.store.save_remote_set(row["id"], tenant, user, remote_id=remote_id, revision=revision,
                                   digest=row["digest"])
        return remote_id, revision

    @staticmethod
    async def _existing(call) -> dict[str, Any] | None:
        """The record a GET returns, or None when the evaluation service no longer has it."""
        try:
            return await call
        except ApiError as exc:
            if exc.code != "not_found":
                raise
            return None

    async def _ensure_source(self, token: str, row: dict[str, Any], workspace_id: str,
                             delegation: Delegation) -> str:
        """This user's ``api_gateway`` data source for the package, pointed at the version's gateway profile."""
        package_id = row["package_id"]
        body = {"name": res.clip(f"kb-suite {package_id}", REMOTE_NAME_CHARS), "mode": "connection",
                "provider": "api_gateway",
                "connection": {"url": self.config.gateway_url, "profile": f"{package_id}@{row['version']}",
                               "token": self.config.gateway_token, "evaluation_workspace_id": workspace_id}}
        remote_id = self.store.remote_source(package_id, delegation.tenant, delegation.user)
        current = await self._existing(self.client.get_data_source(token, remote_id)) if remote_id else None
        if current is not None:
            await self.client.update_data_source(token, remote_id, {**body, "revision": int(current["revision"])})
            return remote_id
        created = await self.client.create_data_source(token, body)
        self.store.save_remote_source(package_id, delegation.tenant, delegation.user, str(created["id"]))
        return str(created["id"])

    # ---------- starting ----------

    def _chosen_set(self, package_id: str, set_id: str | None) -> dict[str, Any]:
        chosen = set_id or self.store.settings(package_id)["set_id"]
        if not chosen:
            raise ApiError("bad_request", "这个包还没有评测题集，先在设置里导入")
        row = self.store.eval_set(chosen)
        if row is None or row["package_id"] != package_id:
            raise ApiError("bad_request", "题集不属于这个包")
        return row

    async def start(self, package_id: str, version: str, *, set_id: str | None, caller: Caller,
                    auto: bool = False) -> dict[str, Any]:
        return await self._start(package_id, version, set_id, caller.delegation, caller.name, auto)

    async def _start(self, package_id: str, version: str, set_id: str | None, delegation: Delegation | None,
                     name: str, auto: bool) -> dict[str, Any]:
        self._require_enabled()
        if delegation is None or not delegation.token:
            raise ApiError("auth_required", "评测要以用户身份发起（缺委托令牌）")
        if await self.registry.get_version(package_id, version) is None:
            raise ApiError("not_found", "版本不存在")
        set_row = self._chosen_set(package_id, set_id)
        async with self._start_lock:
            open_rows = self.store.open_evaluations(delegation.tenant, delegation.user)
            busy = [r for r in open_rows if r["state"] != "waiting_auth"]
            if busy:
                raise ApiError("conflict", f"你已有一个评测在进行（{busy[0]['package_id']} {busy[0]['version']}），"
                               "评测服务每人同时只跑一个", evaluation_id=busy[0]["id"])
            await self.credentials.token(delegation)
            stamp = self._now()
            row = {"id": new_id("ev"), "package_id": package_id, "version": version, "set_id": set_row["id"],
                   "set_revision": set_row["revision"], "case_ids": [c["case_id"] for c in set_row["cases"]],
                   "state": "queued", "auto": int(auto), "tenant": delegation.tenant, "user": delegation.user,
                   "user_name": name or delegation.user, "created_at": stamp, "updated_at": stamp}
            self.store.insert_evaluation(row)
        await self._publish(row)
        self._spawn(row["id"], delegation)
        return {"id": row["id"], "state": "queued"}

    async def on_version_created(self, package_id: str, version: str, *, delegation: Delegation | None,
                                 name: str = "") -> dict[str, Any] | None:
        """Hook for a newly registered version: evaluate it when "evaluate before publishing" is on.

        Runs as the user who registered the version (their delegation). Returns ``{id, state}``,
        ``{error: {code, message}}`` when it could not start, or None when the switch is off. Never raises:
        publishing must not fail because of an evaluation.
        """
        settings = self.store.settings(package_id)
        if not settings["auto_before_publish"] or not settings["set_id"]:
            return None
        try:
            return await self._start(package_id, version, None, delegation, name, True)
        except ApiError as exc:
            logger.warning("automatic evaluation of %s@%s not started: %s", package_id, version, exc.message)
            return {"error": {"code": exc.code, "message": exc.message}}

    def _spawn(self, evaluation_id: str, delegation: Delegation) -> None:
        task = self._tasks.get(evaluation_id)
        if task is not None and not task.done():
            return
        self._tasks[evaluation_id] = asyncio.create_task(self._drive(evaluation_id, delegation),
                                                         name=f"evaluation-{evaluation_id}")

    def resume_for(self, caller: Caller) -> list[str]:
        """Pick up the caller's evaluations whose task is gone (after a restart, or waiting for a login)."""
        delegation = caller.delegation
        if delegation is None or not delegation.token or self.config.missing():
            return []
        resumed = []
        rows = self.store.open_evaluations(delegation.tenant, delegation.user)
        rows += self.store.pending_attributions(delegation.tenant, delegation.user)
        for row in rows:
            task = self._tasks.get(row["id"])
            if task is None or task.done():
                self._spawn(row["id"], delegation)
                resumed.append(row["id"])
        return resumed

    async def wait(self, evaluation_id: str) -> None:
        """Wait for an evaluation's background task (tests, shutdown)."""
        task = self._tasks.get(evaluation_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def aclose(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.client is not None:
            await self.client.aclose()
        self.store.close()

    # ---------- the background task ----------

    async def _drive(self, evaluation_id: str, delegation: Delegation) -> None:
        login = _Login(delegation)
        try:
            await self._run(evaluation_id, login)
        except ApiError as exc:
            state = "waiting_auth" if exc.code == "auth_required" else "failed"
            await self._update(evaluation_id, state=state, error={"code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001 - a background task must end in a recorded state, never vanish
            logger.exception("evaluation %s stopped unexpectedly", evaluation_id)
            await self._update(evaluation_id, state="failed", error={"code": "internal", "message": "评测编排出错"})

    async def _run(self, evaluation_id: str, login: _Login) -> None:
        row = self.store.evaluation(evaluation_id)
        if row["state"] not in FINISHED:
            await self._fresh_login(login, force=True)
            if not row["run_id"]:
                row = await self._setup(row, login)
            run = await self._watch(row, login)
            row = await self._finish(row, run, login)
        await self._attribute(row, login)

    async def _fresh_login(self, login: _Login, *, force: bool = False) -> bool:
        """Renew the delegation when due; exchange again when the token runs low. True when it was exchanged."""
        login.delegation = await self.credentials.renewed(login.delegation)
        now = self._clock()
        low = login.token is None or login.token.expires_at - now < self.config.renew_below_s
        if login.token is not None and not force and now - login.exchanged_at < MIN_PUSH_INTERVAL_S:
            return False
        if not (force or low):
            return False
        login.token = await self.credentials.fresh_token(login.delegation)
        login.exchanged_at = now
        return True

    async def _setup(self, row: dict[str, Any], login: _Login) -> dict[str, Any]:
        set_row = self.store.eval_set(row["set_id"])
        if set_row is None or set_row["revision"] != row["set_revision"]:
            raise ApiError("conflict", "发起评测后题集改过，请重新发起")
        package_ref = await self.packages.package_ref(row["package_id"], row["version"])
        token = login.token.access_token
        remote_set, set_revision = await self._ensure_remote_set(token, set_row, login.delegation)
        workspace_id = await self.workspaces.evaluation_workspace(login.delegation, row["package_id"])
        source_id = await self._ensure_source(token, row, workspace_id, login.delegation)
        prep = await self.client.prepare(token, request_id=f"{row['id']}-prep", package_ref=package_ref,
                                         data_source_id=source_id)
        if prep.get("status") != "ready":
            raise ApiError("unavailable", "评测服务没有准备好这个包")
        run = await self.client.start_run(token, {
            "request_id": row["id"], "preparation_id": prep["id"], "eval_set_id": remote_set,
            "eval_set_revision": set_revision, "concurrency": self.config.concurrency})
        remote = {"eval_set_id": remote_set, "case_revision": set_revision, "data_source_id": source_id,
                  "preparation_id": prep["id"], "package_ref": package_ref}
        return await self._update(row["id"], run_id=str(run["id"]), workspace_id=workspace_id, remote=remote,
                                  state="running", error=None)

    async def _push(self, login: _Login, run_id: str) -> None:
        """Hand the current token to the run; a run that already stopped does not need it."""
        try:
            await self.client.credentials(login.token.access_token, run_id)
        except ApiError as exc:
            if exc.code != "conflict":
                raise

    async def _watch(self, row: dict[str, Any], login: _Login) -> dict[str, Any]:
        resumes = 0
        while True:
            if await self._fresh_login(login):
                await self._push(login, row["run_id"])
            run = await self.client.get_run(login.token.access_token, row["run_id"])
            status = str(run.get("status") or "")
            if status in FINISHED:
                return run
            if status in STALLED:
                if resumes >= RESUMES:
                    error = run.get("error") if isinstance(run.get("error"), dict) else {}
                    code = "auth_required" if status == "waiting_auth" else "unavailable"
                    raise ApiError(code, str(error.get("message") or "评测服务的运行停下来了"))
                resumes += 1
                await self._push(login, row["run_id"])
            elif row["state"] != "running":
                row = await self._update(row["id"], state="running", error=None)
            await self._sleep(self.config.poll_s)

    async def _read_cases(self, token: str, run_id: str, case_ids: list[str]) -> list[dict[str, Any]]:
        limit = asyncio.Semaphore(FETCH_CONCURRENCY)

        async def one(index: int) -> dict[str, Any]:
            async with limit:
                try:
                    case = await self.client.case(token, run_id, index)
                except ApiError as exc:
                    if exc.code == "auth_required":
                        raise
                    logger.warning("case %d of run %s not read: %s", index, run_id, exc.message)
                    case = None
            return res.case_result(case_ids[index], case)

        return list(await asyncio.gather(*(one(index) for index in range(len(case_ids)))))

    async def _finish(self, row: dict[str, Any], run: dict[str, Any], login: _Login) -> dict[str, Any]:
        await self._fresh_login(login)
        status = str(run["status"])
        results = await self._read_cases(login.token.access_token, row["run_id"], row["case_ids"])
        summary = res.summary_of((run.get("summary") or {}).get("score"), results)
        remote = row.get("remote") or {}
        summary.update(run_id=row["run_id"], run_status=status, eval_set_id=run.get("eval_set_id") or remote.get(
            "eval_set_id"), case_revision=run.get("case_revision") or remote.get("case_revision"))
        waiting = status == "completed" and res.has_failures(summary)
        error = run.get("error") if status != "completed" and isinstance(run.get("error"), dict) else None
        return await self._update(row["id"], state=status, summary=summary, results=results, error=error,
                                  attribution={"state": "pending" if waiting else "none", "rows": []},
                                  finished_at=self._now())

    async def _attribute(self, row: dict[str, Any], login: _Login) -> None:
        if (row.get("attribution") or {}).get("state") != "pending":
            return
        try:
            value = await self._wait_for_suggestions(row, login)
        except ApiError as exc:
            if exc.code == "auth_required":
                return  # stays pending: the starter's next visit with a delegation resumes the wait
            value = {"state": "failed", "rows": [], "error": exc.message}
        await self._update(row["id"], attribution=value)
        await self._publish(self.store.evaluation(row["id"]))

    async def _wait_for_suggestions(self, row: dict[str, Any], login: _Login) -> dict[str, Any]:
        deadline = self._clock() + self.config.suggestions_wait_s
        regenerations = 0
        while self._clock() < deadline:
            await self._fresh_login(login)
            token = login.token.access_token
            artifacts = (await self.client.get_run(token, row["run_id"])).get("artifacts") or {}
            state = artifacts.get("suggestions")
            if state == "ready" and artifacts.get("status") != "generating":
                text = await self.client.artifact(token, row["run_id"], "suggestions.md")
                return {"state": "ready", "rows": res.parse_suggestions(text)}
            if state == "failed":
                message = str(artifacts.get("suggestions_error") or "")
                if "登录" not in message or regenerations >= REGENERATIONS:
                    return {"state": "failed", "rows": [], "error": message[:500] or "评测服务没有生成失败归因"}
                regenerations += 1
                await self.client.regenerate(token, row["run_id"])
            await self._sleep(self.config.poll_s)
        return {"state": "unavailable", "rows": [], "error": "等待失败归因超时"}

    # ---------- reading ----------

    @staticmethod
    def item(row: dict[str, Any]) -> dict[str, Any]:
        """One evaluation as listed (contract §9) plus who started it, the set, and the attribution state."""
        summary = row.get("summary") or {}
        item = {"id": row["id"], "state": row["state"], "score": summary.get("score"),
                "cases": summary.get("total", len(row["case_ids"])), "passed": summary.get("pass"),
                "partial": summary.get("partial"), "failed": failed_count(summary) if summary else None,
                "at": row.get("finished_at") or row["created_at"], "version": row["version"], "set_id": row["set_id"],
                "auto": bool(row["auto"]), "by": {"id": row["user"], "name": row["user_name"]},
                "attribution": (row.get("attribution") or {}).get("state")}
        if row.get("error"):
            item["error"] = row["error"]
        return item

    def listing(self, package_id: str, version: str) -> list[dict[str, Any]]:
        return [self.item(row) for row in self.store.evaluations(package_id, version)]

    def evaluation(self, evaluation_id: str) -> dict[str, Any]:
        row = self.store.evaluation(evaluation_id)
        if row is None:
            raise ApiError("not_found", "评测不存在")
        return row

    def detail(self, row: dict[str, Any]) -> dict[str, Any]:
        return {**self.item(row), "package_id": row["package_id"], "summary": row.get("summary"),
                "routed": row.get("routed")}

    def failures(self, row: dict[str, Any], category: str | None = None) -> list[dict[str, Any]]:
        """Failed, partial and error cases with their category (knowledge | usage | data) and attribution rows."""
        by_case = res.attribution_by_case((row.get("attribution") or {}).get("rows") or [], row["case_ids"])
        items = []
        for result in row.get("results") or []:
            if result["verdict"] not in res.FAILING:
                continue
            rows = by_case.get(result["case_id"], [])
            found = res.category_of(rows)
            if category and found != category:
                continue
            items.append({"case_id": result["case_id"], "question": result["question"],
                          "expected": result["expected"], "actual": result["actual"], "verdict": result["verdict"],
                          "reason": result["reason"], "category": found,
                          "attributions": [_attribution_view(r) for r in rows]})
        return items

    def latest_summary(self, package_id: str, version: str, parent: str | None = None) -> dict[str, Any] | None:
        """``health.eval`` of a version and ``eval`` of its overview.

        The newest completed evaluation, and the parent version's score only when the parent was evaluated on
        the same question set revision.
        """
        latest = self.store.latest_completed(package_id, version)
        if latest is None:
            return None
        summary = latest["summary"]
        previous = None
        if parent:
            before = self.store.latest_completed(package_id, parent, set_id=latest["set_id"],
                                                 set_revision=latest["set_revision"])
            previous = before["summary"]["score"] if before else None
        return {"score": summary["score"], "cases": summary["total"], "failed": failed_count(summary),
                "at": latest["finished_at"], "previous": previous, "evaluation_id": latest["id"]}

    def todos(self, package_id: str, version: str) -> list[dict[str, Any]]:
        """Overview todos of this part.

        Failed cases attributed to the data mapping (for the data source page) and to the question itself (for
        the question set in the settings).
        """
        counts: dict[str, int] = {}
        for todo in self.store.todos(package_id, version):
            counts[todo["kind"]] = counts.get(todo["kind"], 0) + 1
        found = []
        for kind, (name, goto) in TODO_KINDS.items():
            if counts.get(kind):
                found.append({"kind": name, "count": counts[kind], "goto": goto})
        return found

    def forget_package(self, package_id: str) -> None:
        self.store.forget_package(package_id)

    # ---------- optimization ----------

    def _full_texts(self, row: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Unclipped questions and references by case ID while the set is still at the evaluated revision."""
        set_row = self.store.eval_set(row["set_id"])
        if set_row is None or set_row["revision"] != row["set_revision"]:
            return {}
        return {case["case_id"]: case for case in set_row["cases"]}

    async def optimize(self, package_id: str, version: str, evaluation_id: str, caller: Caller) -> dict[str, Any]:
        """Route failed cases by attribution.

        A/B go to the modeling workspace as requests, C to the data source page's todos, D (the question itself)
        to the question set's todos, E (a runtime error) is only listed for a new run; the rest, attributed
        otherwise or not at all, make the RSI question set. Done once per evaluation; repeated calls return the
        first result.
        """
        row = self.evaluation(evaluation_id)
        if (row["package_id"], row["version"]) != (package_id, version):
            raise ApiError("bad_request", "评测不属于这个包版本")
        lock = self._route_locks.setdefault(evaluation_id, asyncio.Lock())
        async with lock:
            row = self.evaluation(evaluation_id)
            if row.get("routed"):
                return row["routed"]
            if row["state"] != "completed":
                raise ApiError("conflict", "评测还没有完成")
            if (row.get("attribution") or {}).get("state") == "pending":
                raise ApiError("conflict", "失败归因还在生成，稍后再试")
            result = await self._route(row, caller)
            optimization_id = new_id("opt")
            routed = {"id": optimization_id, **result}
            rsi = routed.get("rsi")
            if rsi is not None:
                # the plugin's rsi_start takes the rsi part as it is and records the task under this ID
                rsi["optimization_id"] = optimization_id
            self.store.insert_optimization({"id": optimization_id, "package_id": package_id, "version": version,
                                            "evaluation_id": evaluation_id, "routed": routed,
                                            "created_at": self._now()})
            await self._update(evaluation_id, routed=routed)
            return routed

    @staticmethod
    def optimization_item(row: dict[str, Any]) -> dict[str, Any]:
        """An optimization as listed: what was routed, and the RSI task started from it (state is Swarm's)."""
        routed = row["routed"]
        rsi = {"task_id": row["rsi_task_id"], "adopted": bool(row["adopted"])} if row["rsi_task_id"] else None
        return {"id": row["id"], "version": row["version"], "evaluation_id": row["evaluation_id"],
                "routed": routed.get("routed"), "retest": routed.get("retest") or [],
                "cases": len(((routed.get("rsi") or {}).get("dataset") or {}).get("cases") or []),
                "rsi": rsi, "at": row["created_at"]}

    def optimizations(self, package_id: str, version: str | None) -> list[dict[str, Any]]:
        return [self.optimization_item(row) for row in self.store.optimizations(package_id, version)]

    def record_rsi_task(self, package_id: str, optimization_id: str, task_id: str) -> dict[str, Any]:
        """The plugin backend started the RSI task of an optimization in Swarm; remember its ID."""
        row = self.store.optimization(optimization_id)
        if row is None or row["package_id"] != package_id:
            raise ApiError("not_found", "优化记录不存在")
        if not (row["routed"].get("rsi") or {}).get("dataset"):
            raise ApiError("conflict", "这次优化没有 RSI 题集")
        if row["rsi_task_id"] not in (None, task_id):
            raise ApiError("conflict", "这次优化已经登记过另一个 RSI 任务")
        self.store.set_rsi_task(optimization_id, task_id)
        return self.optimization_item(self.store.optimization(optimization_id))

    def mark_adopted(self, package_id: str, task_id: str) -> int:
        """For the answer guide (§8): an RSI task's result was adopted. Returns how many records it marked."""
        return self.store.mark_adopted(package_id, task_id)

    @staticmethod
    def _failing_ids(row: dict[str, Any], attribution: dict[str, Any], failing: dict[str, Any]) -> list[str]:
        """Case IDs of an attribution row's 1-based case numbers that failed in this evaluation."""
        ids = []
        for number in attribution["cases"]:
            case_id = row["case_ids"][number - 1] if 1 <= number <= len(row["case_ids"]) else None
            if case_id in failing:
                ids.append(case_id)
        return ids

    async def _route(self, row: dict[str, Any], caller: Caller) -> dict[str, Any]:
        failing = {item["case_id"]: item for item in self.failures(row)}
        modeling, mapping, case_fix, retest = set(), set(), set(), set()
        requests, todos = [], []
        for attribution in (row.get("attribution") or {}).get("rows") or []:
            ids = self._failing_ids(row, attribution, failing)
            code = attribution["code"]
            if not ids:
                continue
            if code in TO_MODELING:
                body = self._request_body(row, attribution, [failing[i] for i in ids])
                created = await self.registry.create_request(row["package_id"], body, caller)
                requests.append(str(created.get("request_id") or created.get("id") or ""))
                modeling.update(ids)
            elif code == TO_MAPPING:
                todos += [self._todo(row, "mapping", attribution, failing[i]) for i in ids]
                mapping.update(ids)
            elif code == TO_CASE_FIX:
                todos += [self._todo(row, "case_fix", attribution, failing[i]) for i in ids]
                case_fix.update(ids)
            elif code == TO_RETEST:
                retest.update(ids)
        self.store.add_todos(todos)
        routed = modeling | mapping | case_fix | retest
        rest = [failing[i] for i in row["case_ids"] if i in failing and i not in routed]
        counts = {"modeling": len(modeling), "mapping": len(mapping), "case_fix": len(case_fix),
                  "retest": len(retest)}
        return {"routed": counts, "requests": requests, "retest": [i for i in row["case_ids"] if i in retest],
                "rsi": await self._rsi(row, rest, self._full_texts(row))}

    @staticmethod
    def _request_body(row: dict[str, Any], attribution: dict[str, Any], items: list[dict[str, Any]]) -> dict:
        """A request for the modeling workspace (kind ``eval_fix``): one per attributed root cause."""
        cases = [_case_brief(item) for item in items]
        return {"kind": "eval_fix", "version": row["version"], "evaluation_id": row["id"],
                "attribution": attribution["code"], "label": attribution["label"],
                "evidence": attribution["evidence"], "suggestion": attribution["suggestion"],
                "targets": attribution["targets"], "cases": cases}

    def _todo(self, row: dict[str, Any], kind: str, attribution: dict[str, Any],
              item: dict[str, Any]) -> dict[str, Any]:
        detail = {"question": item["question"], "expected": item["expected"], "reason": item["reason"],
                  "label": attribution["label"], "evidence": attribution["evidence"],
                  "suggestion": attribution["suggestion"], "targets": attribution["targets"]}
        return {"evaluation_id": row["id"], "case_id": item["case_id"], "kind": kind, "package_id": row["package_id"],
                "version": row["version"], "detail": detail, "created_at": self._now()}

    async def _rsi(self, row: dict[str, Any], items: list[dict[str, Any]],
                   texts: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
        """The RSI question set (Swarm RSI format) of the remaining cases; None when nothing remains."""
        if not items:
            return None
        cases = []
        for item in items:
            full = texts.get(item["case_id"]) or {}
            cases.append({"case_id": item["case_id"], "input": full.get("question") or item["question"],
                          "reference": {"answer": full.get("reference") or item["expected"]}})
        package = await self.registry.get_package(row["package_id"]) or {}
        name = f"消费智能体 × {package.get('name') or row['package_id']} {row['version']} · {len(cases)} 题"
        return {"name": res.clip(name, RSI_NAME_CHARS - 1), "target_agent": "kb-consumer",
                "package": {"id": row["package_id"], "version": row["version"]}, "dataset": {"cases": cases}}
