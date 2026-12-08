"""Durable update batches. A batch owns its pause until committed or cancelled.

Workspace mutation belongs to the caller's ChangeTx. Hold the existing project lock
across prepare_commit, ChangeTx and record_commit. A process crash in between keeps
the pause: reconcile the batch marker against Git before abort_commit/record_commit.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
import uuid

from ..workspace.errors import WorkspaceError
from .references import dependency_name, identifier, validate_reference
from .storage import read_state, state_path, write_state

_INPUT_KEYS = ("dependency", "plugin", "source", "target", "expected_head", "mode",
               "plugin_version", "parser_version")


def _fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _bounded(value, name: str, limit: int = 256) -> str:
    invalid_text = not isinstance(value, str) or not value or len(value) > limit
    if invalid_text or any(ord(c) < 32 for c in value):
        raise WorkspaceError(f"更新输入无效：{name}", 422, "invalid_dependency")
    return value


class UpdateStore:
    """No writes occur on construction; ordinary projects never acquire a pause."""

    def __init__(self, manager):
        self.manager = manager

    def _path(self, project_id):
        return state_path(self.manager, f"updates/{identifier(project_id)}.json")

    def _read(self, project_id):
        state = read_state(self._path(project_id), {"format": 1, "active": None, "batches": {}, "requests": {}})
        invalid_collections = not isinstance(state.get('batches'), dict) or not isinstance(state.get('requests'), dict)
        if (invalid_collections or (state.get('active') is not None and state['active'] not in state['batches'])):
            raise WorkspaceError("更新批次记录不完整", 503, "dependency_state_invalid")
        unfinished = []
        for update_id, batch in state["batches"].items():
            if not isinstance(batch, dict) or batch.get("status") not in ("active", "committing", "completed", "cancelled"):
                raise WorkspaceError("更新批次状态无效", 503, "dependency_state_invalid")
            if batch["status"] in ("active", "committing"):
                unfinished.append(update_id)
        if unfinished != ([state["active"]] if state["active"] is not None else []):
            raise WorkspaceError("更新暂停记录与批次状态不一致", 503, "dependency_state_invalid")
        return state

    def _save(self, project_id, state):
        write_state(self._path(project_id), state)

    @staticmethod
    def _batch(state, update_id):
        batch = state["batches"].get(identifier(update_id, "update_id"))
        if not isinstance(batch, dict):
            raise WorkspaceError("更新批次已失效", 409, "update_inactive")
        return batch

    @staticmethod
    def _active(state, update_id):
        batch = UpdateStore._batch(state, update_id)
        if state["active"] != update_id or batch.get("status") != "active":
            raise WorkspaceError("更新批次已结束或不属于当前暂停", 409, "update_inactive")
        return batch

    def begin(self, project_id, *, dependency, plugin, source, target, expected_head,
              request_id, mode, plugin_version, parser_version, selectable=True, busy=False):
        """Validate current target availability externally while holding the same project lock.

        selectability is tested only for a new request: stopping recommendation later
        does not revoke an existing batch. Current Hub authorization remains a caller check.
        """
        inputs = {
            "dependency": dependency_name(dependency), "plugin": dependency_name(plugin),
            "source": validate_reference(source), "target": validate_reference(target),
            "expected_head": _bounded(expected_head, "expected_head"),
            "mode": _bounded(mode, "mode"), "plugin_version": _bounded(plugin_version, "plugin_version"),
            "parser_version": _bounded(parser_version, "parser_version"),
        }
        if inputs["source"]["ontology_id"] != inputs["target"]["ontology_id"]:
            raise WorkspaceError("不能更换依赖来源", 409, "dependency_source_changed")
        request_id = identifier(request_id, "request_id")
        fingerprint = _fingerprint(inputs)
        with self.manager._project_lock(project_id):
            self.manager.project_root(project_id)
            state = self._read(project_id)
            previous = state["requests"].get(request_id)
            if previous is not None:
                if previous["fingerprint"] != fingerprint:
                    raise WorkspaceError("同一请求标识不能用于不同输入", 409, "request_conflict")
                return copy.deepcopy(state["batches"][previous["update_id"]])
            if busy or state["active"] is not None:
                raise WorkspaceError("项目有进行中的任务，请先完成或取消", 409, "project_busy")
            if not selectable:
                raise WorkspaceError("目标版本尚未通知或已停止推荐", 409, "version_not_selectable")
            update_id = uuid.uuid4().hex
            batch = {**inputs, "update_id": update_id, "request_id": request_id,
                     "status": "active", "started_at": time.time(), "project_id": project_id}
            state["active"] = update_id
            state["batches"][update_id] = batch
            state["requests"][request_id] = {"fingerprint": fingerprint, "update_id": update_id}
            self._save(project_id, state)
            return copy.deepcopy(batch)

    def current(self, project_id):
        with self.manager._project_lock(project_id):
            state = self._read(project_id)
            return copy.deepcopy(state["batches"].get(state["active"]))

    def for_request(self, project_id, request_id):
        with self.manager._project_lock(project_id):
            previous = self._read(project_id)["requests"].get(identifier(request_id, "request_id"))
            return self.get(project_id, previous["update_id"]) if previous else None

    def get(self, project_id, update_id):
        with self.manager._project_lock(project_id):
            return copy.deepcopy(self._batch(self._read(project_id), update_id))

    def assert_active(self, project_id, update_id, **inputs):
        """Verify a worker/result still belongs to this batch and its fixed inputs."""
        with self.manager._project_lock(project_id):
            batch = self._active(self._read(project_id), update_id)
            for key, value in inputs.items():
                if key not in _INPUT_KEYS:
                    raise ValueError(f"Unknown update input: {key}")
                if key in ("source", "target"):
                    value = validate_reference(value)
                if batch[key] != value:
                    raise WorkspaceError("更新输入已变化，请取消后重新发起", 409, "update_input_changed")
            return copy.deepcopy(batch)

    def cancel(self, project_id, update_id, *, request_id, actor=""):
        identifier(request_id, "request_id")
        with self.manager._project_lock(project_id):
            state = self._read(project_id)
            batch = self._batch(state, update_id)
            if batch["status"] == "cancelled":
                return copy.deepcopy(batch)
            if batch["status"] == "committing":
                raise WorkspaceError("更新提交正在保存或恢复，请稍后取消", 409, "project_busy")
            self._active(state, update_id)
            batch.update(status="cancelled", ended_at=time.time(), cancel_request_id=request_id,
                         cancelled_by=str(actor)[:256])
            state["active"] = None
            self._save(project_id, state)
            return copy.deepcopy(batch)

    def prepare_commit(self, project_id, update_id, *, request_id, candidate_digest, **inputs):
        """Durably mark the ambiguous crash window before starting ChangeTx."""
        request_id = identifier(request_id, "request_id")
        candidate_digest = _bounded(candidate_digest, "candidate_digest", 80)
        if not re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", candidate_digest):
            raise WorkspaceError("候选摘要无效", 422, "invalid_dependency")
        with self.manager._project_lock(project_id):
            state = self._read(project_id)
            batch = self._batch(state, update_id)
            if batch["status"] in ("committing", "completed"):
                if (batch.get("finish_request_id") == request_id
                        and batch.get("candidate_digest") == candidate_digest):
                    return copy.deepcopy(batch)
                raise WorkspaceError("该批次已有完成请求", 409, "update_inactive")
            self.assert_active(project_id, update_id, **inputs)
            batch.update(status="committing", finish_request_id=request_id,
                         candidate_digest=candidate_digest, commit_started_at=time.time())
            self._save(project_id, state)
            return copy.deepcopy(batch)

    def record_commit(self, project_id, update_id, *, request_id, commit):
        """Call only after verifying the committed tree carries this batch's marker."""
        request_id = identifier(request_id, "request_id")
        commit = _bounded(commit, "commit", 64)
        with self.manager._project_lock(project_id):
            state = self._read(project_id)
            batch = self._batch(state, update_id)
            if batch.get("finish_request_id") != request_id:
                raise WorkspaceError("完成请求不属于此更新批次", 409, "update_inactive")
            if batch["status"] == "completed" and batch.get("commit") == commit:
                return copy.deepcopy(batch)
            if batch["status"] != "committing" or state["active"] != update_id:
                raise WorkspaceError("更新批次已失效", 409, "update_inactive")
            batch.update(status="completed", commit=commit, ended_at=time.time())
            state["active"] = None
            self._save(project_id, state)
            return copy.deepcopy(batch)

    def abort_commit(self, project_id, update_id, *, request_id):
        """Return to active only after ChangeTx rollback/Git reconciliation succeeded."""
        with self.manager._project_lock(project_id):
            state = self._read(project_id)
            batch = self._batch(state, update_id)
            if (batch["status"] != "committing" or state["active"] != update_id
                    or batch.get("finish_request_id") != request_id):
                raise WorkspaceError("更新批次已失效", 409, "update_inactive")
            batch["status"] = "active"
            for key in ("finish_request_id", "candidate_digest", "commit_started_at"):
                batch.pop(key, None)
            self._save(project_id, state)
            return copy.deepcopy(batch)
