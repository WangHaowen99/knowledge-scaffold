"""两种引擎共用的项目工具边界和来源审计。Shell 的最终判定由内核执行。"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from contextvars import ContextVar
from pathlib import Path

from ...governance.project_scope import DENIED, ProjectScope, SCOPE_NOTE
from .. import audit

turn_scope = ContextVar("turn_scope", default=SCOPE_NOTE)


def instructions(history, text="") -> str:
    messages = [event.get("prompt") or event.get("text") or "" for event in history if event.get("type") == "user_message"]
    messages.append(text)
    rules = {
        "仅用本项目获准的原始资料，不引用外部资料或成品包。": r"只[能允许读取用]*本项目|仅使用|仅限|禁止.*(?:参考|其他项目)|只读取",
        "禁止联网。": r"(?:不|禁止|严禁|不得|不要).*?(?:联网|网络|外网)",
        "禁止生成模拟数据文件；缺失分支仅用明确标注的不落库假设。": r"(?:不|禁止|严禁|不得|不要).*?(?:mock|模拟数据|测试数据)|不落库",
        "不得修改原始资料及记录。": r"只读|(?:不|禁止|严禁|不得|不要).*?(?:修改|改动|变更)",
    }
    return SCOPE_NOTE + "".join(note for note, pattern in rules.items()
                                if any(re.search(pattern, message, re.I) for message in messages))


def record(scope, action, tool, **detail):
    audit.record(type="ops", action="agent.scope." + action, actor="agent", actor_kind="agent",
                 project_id=scope.project, detail={"tool": tool, **detail})


def check(cwd: Path, tool: str, args: dict) -> str | None:
    scope = ProjectScope.for_root(cwd)
    if not scope:
        return None
    if tool in ("Bash", "bash", "powershell"):
        try:
            words = shlex.split(str(args.get("command", "")))
        except ValueError:
            words = []
        prefixes = ("../", str(scope.data) + "/", "ontology/testcase/", "./ontology/testcase/")
        paths = [word for word in words if word.startswith(prefixes) or word == ".."]
    elif tool in ("Read", "Glob", "Grep", "Write", "Edit", "NotebookEdit", "read_file", "list_files",
                  "glob", "grep", "write_file", "edit_file"):
        paths = [args[key] for key in ("file_path", "path", "directory", "notebook_path") if args.get(key)]
    else:
        return None
    for path in paths:
        if not isinstance(path, str) or not scope.allows(path):
            record(scope, "denied", tool, reason="outside_project")
            return DENIED
        target = (scope.root / path).resolve()
        if target.is_relative_to(scope.root / "ontology/testcase"):
            record(scope, "source_request", tool, source=str(target.relative_to(scope.root))[:240])
    return None


def before_tool(cwd: Path, event: dict, note: str = SCOPE_NOTE) -> dict:
    tool = event.get("tool_name", "")
    args = event.get("tool_input") or {}
    result = {"hookEventName": "PreToolUse"}
    if tool in ("Task", "Agent") and isinstance(args.get("prompt"), str):
        result["updatedInput"] = {**args, "prompt": note + "\n" + args["prompt"]}
    else:
        reason = check(cwd, tool, args)
        if not reason:
            return {}
        result.update(permissionDecision="deny", permissionDecisionReason=reason)
    return {"hookSpecificOutput": result}


def after_tool(cwd: Path, event: dict) -> dict:
    scope = ProjectScope.for_root(cwd)
    if not scope:
        return {}
    tool = event.get("tool_name")
    response = event.get("tool_response") or {}
    detail = (response.get("stdout") or response.get("content", "")) if isinstance(response, dict) else response
    failure = event.get("error") or (response.get("stderr") if isinstance(response, dict) else "")
    if isinstance(detail, str) and "\nStderr: " in detail:
        detail, stderr = detail.rsplit("\nStderr: ", 1)
        failure = failure or stderr
    call = str(event.get("tool_use_id") or "")[:96]
    if any(text in str(failure) for text in ("Permission denied", "EACCES", "Operation not permitted", "outside sandbox")):
        record(scope, "denied", tool, reason="filesystem_permission", call=call)
    if "trace_inputs.py" not in str((event.get("tool_input") or {}).get("command", "")):
        return {}
    for line in str(detail)[:16384].splitlines():
        try:
            receipt = json.loads(line.removeprefix("Stdout: "))
            if not isinstance(receipt, dict) or receipt.get("status") != "passed":
                continue
            path = (scope.root / receipt["source"]).resolve()
            if not path.is_relative_to(scope.root / "ontology/testcase") or not path.is_file():
                continue
            with path.open("rb") as handle:
                digest = hashlib.sha256(handle.read(2 * 1024 * 1024 + 1)).hexdigest()
            if digest == receipt.get("source_sha256"):
                record(scope, "verified", tool, source=str(path.relative_to(scope.root))[:240], sha256=digest, call=call)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            continue
    return {}
