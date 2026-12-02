"""The consumer's tool calls → contract consumer-agent/v1 §5 (pure functions, no I/O).

Tool names, payload fields and output formats are the agent-solution consumer's (``origin/main``):
``agent/runtime/adapter.py`` (public event shapes), ``agent/tools/events.py`` (projections),
``agent/tools/business_data/adapters/api_gateway_search.py`` (query output).
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

KINDS = {
    "ontology_context": "read_ontology",
    "ontology_evidence_search": "search_evidence",
    "business_data_search": "query_data",
    "execute_script": "run_script",
}
TARGET_TYPES = frozenset({"root", "object", "operation", "rule", "metric", "script"})
MAX_ROWS = 50
MAX_STDOUT_CHARS = 8000
MAX_SUMMARY_CHARS = 200
MAX_CONTEXT_ITEMS = 6
MAX_CONTEXT_CHARS = 1500
MAX_INSTRUCTIONS_CHARS = 8000
_CONTEXT_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_EVIDENCE_TRAILER = re.compile(r"\s*<runtime-evidence>.*</runtime-evidence>\s*$", re.DOTALL)
_TOOL_STATUS = {"completed": "ok", "success": "ok", "ok": "ok", "cancelled": "cancelled", "canceled": "cancelled"}


def tool_kind(name: str) -> str:
    return KINDS.get(str(name or ""), "other")


def tool_status(status: Any) -> str:
    """Public ``tool.finished.status`` (completed|failed|cancelled) → ok|error|cancelled."""
    return _TOOL_STATUS.get(str(status or "").strip().lower(), "error")


def tool_target(name: str, preview: Mapping[str, Any]) -> dict[str, str] | None:
    kind = tool_kind(name)
    if kind == "read_ontology":
        resource = str(preview.get("resource") or "").strip()
        if resource not in TARGET_TYPES:
            return None
        return {"type": resource, "key": "" if resource == "root" else str(preview.get("key") or "")}
    if kind == "query_data":
        entity = str(preview.get("entity") or "").strip()
        return {"type": "object", "key": entity} if entity else None
    if kind == "run_script":
        operation = str(preview.get("operation_key") or "").strip()
        return {"type": "operation", "key": operation} if operation else None
    return None


def tool_input(name: str, preview: Mapping[str, Any]) -> dict[str, Any]:
    if tool_kind(name) == "run_script":
        arguments = preview.get("arguments")
        return {"operation_key": str(preview.get("operation_key") or ""),
                "arguments": arguments if isinstance(arguments, (dict, list)) else {}}
    return {key: value for key, value in preview.items() if key != "ontology_id"}


def parse_output(text: str) -> dict[str, Any] | None:
    """A tool's raw output as JSON; the trailing ``<runtime-evidence>`` block is dropped first if present."""
    for candidate in (text, _EVIDENCE_TRAILER.sub("", text or "")):
        try:
            value = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def query_output(parsed: Mapping[str, Any] | None) -> dict[str, Any]:
    """``{success, data: {schema, rows}, row_count}`` (api_gateway and friends) → rows (≤50), row_count, columns."""
    if not parsed:
        return {}
    data = parsed.get("data")
    rows = data.get("rows") if isinstance(data, Mapping) else data
    if not isinstance(rows, list):
        rows = []
    schema = data.get("schema") if isinstance(data, Mapping) else None
    columns = [str(item.get("name")) for item in schema or [] if isinstance(item, Mapping) and item.get("name")]
    count = parsed.get("row_count") if parsed.get("row_count") is not None else parsed.get("result_count")
    output: dict[str, Any] = {"rows": rows[:MAX_ROWS],
                              "row_count": count if isinstance(count, int) else len(rows)}
    if columns:
        output["columns"] = columns
    return output


def _hit(item: Mapping[str, Any]) -> dict[str, Any]:
    return {"evidence_id": str(item.get("evidence_id") or ""), "key": str(item.get("key") or ""),
            "resource": str(item.get("resource") or ""), "section": str(item.get("section") or ""),
            "snippet": str(item.get("snippet") or "")}


def evidence_hits(projection: Mapping[str, Any] | None, parsed: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Hits of ``ontology_evidence_search``: the full output when it parses, else the bounded projection."""
    for source in (parsed, projection):
        hits = source.get("hits") if isinstance(source, Mapping) else None
        if isinstance(hits, list):
            return [_hit(item) for item in hits if isinstance(item, Mapping)]
    return []


def receipt_ids(projection: Mapping[str, Any] | None) -> list[str]:
    """Runtime evidence ids (``ev_…``) the consumer attached to a business query."""
    if not isinstance(projection, Mapping):
        return []
    receipts = projection.get("evidence_receipts")
    ids = [str(item.get("evidence_id")) for item in receipts or [] if isinstance(item, Mapping)]
    runtime = projection.get("runtime_evidence")
    if isinstance(runtime, Mapping) and runtime.get("evidence_id"):
        ids.append(str(runtime["evidence_id"]))
    return [i for i in dict.fromkeys(ids) if i]


def script_output(text: str, authoritative: Any) -> tuple[dict[str, Any], bool]:
    """(output, cut) for ``execute_script``: stdout (≤8000 chars) and the validated result if the engine sent one."""
    output: dict[str, Any] = {"stdout": text[:MAX_STDOUT_CHARS]}
    if authoritative is not None:
        output["result"] = authoritative
    return output, len(text) > MAX_STDOUT_CHARS


def summary(kind: str, status: str, output: Mapping[str, Any], error: str = "") -> str:
    if status != "ok":
        text = error or ("已取消" if status == "cancelled" else "失败")
    elif kind == "query_data":
        text = f"返回 {output.get('row_count', 0)} 行"
    elif kind == "search_evidence":
        text = f"{len(output.get('hits') or [])} 处命中"
    elif kind == "run_script":
        text = "已完成"
    else:
        text = "完成"
    return str(text)[:MAX_SUMMARY_CHARS]


def tool_error(payload: Mapping[str, Any]) -> str:
    """The words of a failed tool's error; a data gateway error comes as its JSON text, whose ``message`` it is."""
    error = payload.get("error")
    if isinstance(error, str) and error.lstrip().startswith("{"):
        parsed = parse_output(error)
        error = parsed if parsed is not None else error
    if isinstance(error, Mapping):
        nested = error.get("error") if isinstance(error.get("error"), Mapping) else {}
        error = error.get("message") or error.get("detail") or nested.get("message") or error.get("error_code")
    return str(error or payload.get("error_code") or "")[:MAX_SUMMARY_CHARS]


def _source_label(source: Any) -> str:
    if isinstance(source, Mapping):
        for key in ("title", "name", "path", "doc_id"):
            if source.get(key):
                return str(source[key])
        return ""
    return str(source or "")


def render_question(question: str, context: list[Mapping[str, Any]], instructions: str = "") -> str:
    """The text the consumer gets as the user's request.

    The consumer has no per-run system prompt (``POST /agentic/runs`` takes only the request, structured
    ``arguments`` for deterministic operations, and ontology selection), so the answer instructions go in
    front of the question and the knowledge-base passages onto-hub found go after it, each tagged
    ``[ctx:<id>]``. Without instructions or passages the request is the question alone.

    The consumer's ``api_gateway`` planner reads this text, not the model's query, and onto-data's catalog cuts
    the question out of it by the 「【问题】」 line and the passages' opening line (ontology-data/v1 §6.0); change
    those two only together with onto-data's ``gateway.Q_PATTERN``.
    """
    head = question
    if instructions.strip():
        head = "\n".join(["【回答要求】", instructions.strip(), "", "【问题】", question])
    items = []
    for item in context[:MAX_CONTEXT_ITEMS]:
        ctx_id = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()[:MAX_CONTEXT_CHARS]
        if _CONTEXT_ID.match(ctx_id) and text:
            items.append((ctx_id, _source_label(item.get("source")), text))
    if not items:
        return head
    parts = [head, "", "---", "以下是从知识库检索到的参考资料。回答用到某一段时，在相关句子末尾写上它的编号，"
             "例如 [ctx:" + items[0][0] + "]；没用到的不要写，也不要编造编号。"]
    for ctx_id, source, text in items:
        header = f"[ctx:{ctx_id}]" + (f"（来源：{source}）" if source else "")
        parts.extend(["", header, text])
    return "\n".join(parts)


def interaction_view(raw: Mapping[str, Any]) -> dict[str, Any]:
    """``interaction.requested`` payload or ``structured_content.interaction`` → contract ``interaction``."""
    options = []
    for option in raw.get("options") or []:
        if isinstance(option, Mapping):
            options.append({"id": str(option.get("id") or option.get("option_id") or ""),
                            "label": str(option.get("label") or option.get("value") or "")})
    return {"interaction_id": str(raw.get("interaction_id") or raw.get("id") or ""),
            "type": str(raw.get("type") or "input"),
            "prompt": str(raw.get("prompt") or raw.get("text") or ""),
            "options": options}


def terminal_content(payload: Mapping[str, Any]) -> str:
    """The answer text of ``turn.finished`` (normal path ``content``, fallback path ``final_output``)."""
    content = payload.get("content")
    if content is None:
        content = payload.get("final_output")
    if isinstance(content, Mapping):
        content = content.get("text") or content.get("content") or ""
    return str(content or "")


def terminal_error(payload: Mapping[str, Any]) -> dict[str, str] | None:
    error = payload.get("error")
    if isinstance(error, Mapping):
        return {"code": str(error.get("error_code") or error.get("code") or "engine_error"),
                "message": str(error.get("message") or "")[:500]}
    if error:
        return {"code": str(payload.get("error_code") or "engine_error"), "message": str(error)[:500]}
    return None
