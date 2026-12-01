"""RSI tasks in Swarm that optimise how the consumer agent answers with a package (contract ontology-package/v1 §9).

``plugin.kb_onto.rsi_start``: the package page's 「用 RSI 优化」 first asks onto-hub
(``POST /v1/packages/{pid}/optimizations``), which routes failed questions and returns the part meant for RSI:
``{name, target_agent, package: {id, version}, dataset: {cases: [...]}}`` plus the optimisation record ID.
This module

1. writes ``dataset`` as a JSON file under Swarm's RSI dataset root (``RSI_DATASET_ROOT``, else the RSI
   workspace), in a ``kb-onto/`` folder; RSI copies it into the task when the task is created;
2. asks AgentServer for ``rsi.task.create``: scenario HARNESS judged by a model, three rounds, Swarm's default
   model as optimiser, the third-party expert as the target, and the package each case is answered with
   (``target_agent_metadata.session_context``, as the session context of a conversation);
3. records the task on onto-hub (``…/optimizations/{oid}/rsi-task``), then ``rsi.training.start``.

``plugin.kb_onto.rsi_status`` reads the task and its report; ``plugin.kb_onto.rsi_adopt`` takes the best prompt
(``rsi.harness.install`` returns it for a third-party expert, nothing is installed) and puts it before the
package's answer guide on onto-hub.

Swarm is reached only through ``SwarmHost`` and onto-hub through the ``hub`` callable; tests hand in stand-ins.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

PLUGIN_DIR = "kb-onto"
# the create fields that name the third-party expert RSI drives and what each case hands it
TARGET_AGENT_FIELD = "target_agent_template"
TARGET_METADATA_FIELD = "target_agent_metadata"
MAX_TARGET_METADATA = 16 * 1024
MAX_ITERATIONS = 3
EVALUATION_METHOD = "llm_as_judge"
MAX_CASES = 1000
MAX_DATASET = 5 * 1024 * 1024
CALL_TIMEOUT_S = 60.0
_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# IDs that travel in URL paths (package, optimisation record, RSI task)
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_FILE_PART = re.compile(r"[^A-Za-z0-9_.-]+")
_FALSE = frozenset({"false", "0", "no", "off"})


class RsiError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _text(params: dict[str, Any], name: str, limit: int) -> str:
    value = params.get(name)
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > limit:
        raise RsiError("bad_request", f"{name} 必填，且不超过 {limit} 字")
    return text


def _package(params: dict[str, Any]) -> dict[str, str]:
    package = params.get("package")
    if not isinstance(package, dict):
        raise RsiError("bad_request", "package 应为 {id, version}")
    return {"id": _text(package, "id", 64), "version": _text(package, "version", 32)}


def _cases(params: dict[str, Any]) -> list[dict[str, Any]]:
    dataset = params.get("dataset")
    cases = dataset.get("cases") if isinstance(dataset, dict) else None
    if not isinstance(cases, list) or not cases or len(cases) > MAX_CASES:
        raise RsiError("bad_request", f"dataset.cases 应为 1 到 {MAX_CASES} 道题")
    for index, case in enumerate(cases, start=1):
        if not isinstance(case, dict) or not case.get("case_id") or not case.get("input"):
            raise RsiError("bad_request", f"第 {index} 道题缺少 case_id 或 input")
    return cases


def _ref(params: Any, name: str) -> str:
    value = params.get(name) if isinstance(params, dict) else None
    if not isinstance(value, str) or not _REF.match(value):
        raise RsiError("bad_request", f"{name} 不合法")
    return value


def check_request(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise RsiError("bad_request", "参数应为对象")
    target = _text(params, "target_agent", 64)
    if not _AGENT_ID.match(target):
        raise RsiError("bad_request", "target_agent 不合法")
    package = _package(params)
    if not _REF.match(package["id"]):
        raise RsiError("bad_request", "package.id 不合法")
    return {"name": _text(params, "name", 100), "target_agent": target, "package": package,
            "optimization_id": _ref(params, "optimization_id"), "cases": _cases(params)}


def target_metadata(package: dict[str, str]) -> dict[str, Any]:
    """What each case gives the expert: the package locked as in a consumer conversation."""
    metadata = {"session_context": {"package": {"id": package["id"], "version": package["version"], "mode": "locked"}}}
    if len(json.dumps(metadata, ensure_ascii=False).encode("utf-8")) > MAX_TARGET_METADATA:
        raise RsiError("bad_request", "target_agent_metadata 超过 16 KB")
    return metadata


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def status_of(task: dict[str, Any], report: dict[str, Any] | None) -> dict[str, Any]:
    """``{state, iteration?, best_score?, baseline?, …}`` from ``rsi.task.get`` and ``rsi.report.get``."""
    progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
    report = report or {}
    metrics = report.get("metrics") if isinstance(report.get("metrics"), dict) else {}
    config = task.get("config") if isinstance(task.get("config"), dict) else {}
    found = {
        "state": str(task.get("status") or report.get("status") or "unknown").lower(),
        "name": task.get("name"),
        "iteration": _first(_number(progress.get("iteration")), _number(metrics.get("iterations"))),
        "max_iterations": _number(config.get("max_iterations")),
        "best_score": _number(report.get("best_score")),
        "baseline": _first(_number(report.get("baseline")), _number(progress.get("baseline"))),
        "failure_reason": task.get("failure_reason"),
    }
    out: dict[str, Any] = {}
    for key, value in found.items():
        if value is not None:
            out[key] = value
    return out


def _enabled(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in _FALSE
    return value is None or bool(value)


def _model_name(entry: Any) -> str:
    client = entry.get("model_client_config") if isinstance(entry, dict) else None
    return str(client.get("model_name") or "").strip() if isinstance(client, dict) else ""


class SwarmHost:
    """What the RSI call needs from Swarm, imported lazily (the plugin runs in Swarm's gateway process)."""

    def rsi_enabled(self) -> bool:
        try:
            from jiuwenswarm.common.config import get_config_raw  # noqa: PLC0415 - Swarm modules, present only in Swarm
        except ImportError:  # an older Swarm without the switch: AgentServer decides
            return True
        section = (get_config_raw() or {}).get("rsi") or {}
        return _enabled(section.get("enabled") if isinstance(section, dict) else None)

    def default_model(self) -> str:
        # Swarm's own modules, present only inside Swarm
        from jiuwenswarm.common.config import get_config, get_default_models  # noqa: PLC0415

        config = get_config() or {}
        models = config.get("models") if isinstance(config, dict) else None
        name = _model_name(models.get("default")) if isinstance(models, dict) else ""
        if name:
            return name
        for entry in get_default_models(config):
            name = _model_name(entry)
            if name:
                return name
        return ""

    def dataset_dir(self) -> Path:
        root = os.environ.get("RSI_DATASET_ROOT", "").strip()
        if root:
            return Path(root).expanduser() / PLUGIN_DIR
        from jiuwenswarm.common.paths import get_rsi_dir  # noqa: PLC0415 - Swarm modules, present only in Swarm

        return get_rsi_dir().expanduser() / PLUGIN_DIR

    async def call(self, client: Any, method: str, params: dict[str, Any], *, session_id: str | None,
                   user_id: str | None) -> tuple[bool, dict[str, Any]]:
        # Swarm's own modules, present only inside Swarm
        from jiuwenswarm.common.e2a.request_wire import e2a_from_agent_fields  # noqa: PLC0415

        envelope = e2a_from_agent_fields(
            request_id=f"kb-onto-rsi-{time.time_ns()}", req_method=method, params=params,
            session_id=session_id, user_id=user_id or None, channel_id="web", timestamp=time.time(),
        )
        response = await client.send_request(envelope)
        payload = response.payload if isinstance(response.payload, dict) else {}
        return bool(response.ok), payload


def _file_part(value: str) -> str:
    return _FILE_PART.sub("-", value).strip("-.")[:40] or "x"


def write_dataset(folder: Path, request: dict[str, Any]) -> Path:
    """The question set as a JSON file in ``folder``; the name carries the package and version."""
    package = request["package"]
    body = {"dataset_id": f"kb-onto-{package['id']}-{package['version']}", "cases": request["cases"]}
    data = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
    if len(data) > MAX_DATASET:
        raise RsiError("payload_too_large", "题集太大", 413)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{_file_part(package['id'])}-{_file_part(package['version'])}-{uuid.uuid4().hex[:12]}.json"
    target = folder / name
    partial = folder / f".{name}.part"
    partial.write_bytes(data)
    os.replace(partial, target)
    return target


def _refused(method: str, payload: dict[str, Any]) -> RsiError:
    code = str(payload.get("code") or "INTERNAL_ERROR")
    message = str(payload.get("error") or "RSI 请求失败")
    return RsiError("rsi_failed", f"{method} 失败：{message}（{code}）", 502)


Hub = Callable[[str, str, Any], Awaitable[dict[str, Any]]]


def _hub_error(action: str, reply: dict[str, Any]) -> RsiError:
    body = reply.get("body")
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    status = int(reply.get("status") or 502)
    return RsiError(str(code or "unavailable"), f"{action}：{message or status}", status)


class RsiStarter:
    def __init__(self, host: SwarmHost | None = None) -> None:
        self.host = host or SwarmHost()

    async def _call(self, client: Any, method: str, params: dict[str, Any], *, session_id: str | None,
                    user_id: str | None) -> dict[str, Any]:
        try:
            ok, payload = await asyncio.wait_for(
                self.host.call(client, method, params, session_id=session_id, user_id=user_id), CALL_TIMEOUT_S)
        except asyncio.TimeoutError as exc:
            raise RsiError("unavailable", f"{method} 没有及时应答", 503) from exc
        except (OSError, RuntimeError) as exc:
            raise RsiError("unavailable", f"连不上 AgentServer：{exc}", 503) from exc
        if not ok:
            raise _refused(method, payload)
        return payload

    async def start(self, client: Any, params: Any, *, hub: Hub, session_id: str | None = None,
                    user_id: str | None = None) -> dict[str, Any]:
        request = check_request(params)
        if not self.host.rsi_enabled():
            raise RsiError("rsi_disabled", "Swarm 的 RSI 没有开启，请在 设置 › 实验功能 里打开", 409)
        if client is None:
            raise RsiError("unavailable", "AgentServer 不可用", 503)
        model = self.host.default_model()
        if not model:
            raise RsiError("rsi_no_model", "Swarm 还没有配置默认模型", 409)
        path = write_dataset(self.host.dataset_dir(), request)
        create = {
            "scenario": "HARNESS", "name": request["name"], "input_file": str(path),
            # a third-party expert answers the cases itself: no tester model
            "model_refs": {"optimizer": model},
            "evaluation_method": EVALUATION_METHOD, "max_iterations": MAX_ITERATIONS,
            TARGET_AGENT_FIELD: request["target_agent"],
            TARGET_METADATA_FIELD: target_metadata(request["package"]),
        }
        try:
            created = await self._call(client, "rsi.task.create", create, session_id=session_id, user_id=user_id)
        except RsiError:
            path.unlink(missing_ok=True)  # no task took the copy
            raise
        task_id = str(created.get("task_id") or "")
        if not task_id:
            raise RsiError("rsi_failed", "rsi.task.create 没有返回 task_id", 502)
        record = f"/v1/packages/{request['package']['id']}/optimizations/{request['optimization_id']}/rsi-task"
        registered = await hub("POST", record, {"task_id": task_id})
        if int(registered.get("status") or 0) >= 400:
            where = f"RSI 任务「{request['name']}」（{task_id}）已创建，但没能记到本体包上，没有启动"
            raise _hub_error(where, registered)
        try:
            await self._call(client, "rsi.training.start", {"task_id": task_id}, session_id=session_id,
                             user_id=user_id)
        except RsiError as exc:
            raise RsiError(exc.code, f"RSI 任务「{request['name']}」已创建但没能启动：{exc.message}",
                           exc.status) from exc
        return {"task_id": task_id, "name": request["name"]}

    async def status(self, client: Any, params: Any, *, session_id: str | None = None,
                     user_id: str | None = None) -> dict[str, Any]:
        """``plugin.kb_onto.rsi_status``: the task's state, round and scores; the report is optional."""
        task_id = _ref(params, "task_id")
        if client is None:
            raise RsiError("unavailable", "AgentServer 不可用", 503)
        task = await self._call(client, "rsi.task.get", {"task_id": task_id}, session_id=session_id, user_id=user_id)
        try:
            report = await self._call(client, "rsi.report.get", {"task_id": task_id}, session_id=session_id,
                                      user_id=user_id)
        except RsiError:
            report = None  # a task that has not run has no report yet
        return {"task_id": task_id, **status_of(task, report)}

    async def adopt(self, client: Any, params: Any, *, hub: Hub, session_id: str | None = None,
                    user_id: str | None = None) -> dict[str, Any]:
        """``plugin.kb_onto.rsi_adopt``: the best prompt goes before the package's answer guide."""
        task_id = _ref(params, "task_id")
        package_id = _ref(params, "package_id")
        if client is None:
            raise RsiError("unavailable", "AgentServer 不可用", 503)
        result = await self._call(client, "rsi.harness.install", {"task_id": task_id}, session_id=session_id,
                                  user_id=user_id)
        instructions = result.get("instructions")
        if not isinstance(instructions, str) or not instructions.strip():
            raise RsiError("rsi_no_result", "这个 RSI 任务还没有可采纳的结果", 409)
        reply = await hub("POST", f"/v1/packages/{package_id}/answer-guide",
                          {"instructions": instructions, "mode": "prepend", "rsi_task_id": task_id})
        if int(reply.get("status") or 0) >= 400:
            raise _hub_error("回答指引没有更新", reply)
        return {"task_id": task_id, "instructions": instructions, "answer_guide": reply.get("body")}
