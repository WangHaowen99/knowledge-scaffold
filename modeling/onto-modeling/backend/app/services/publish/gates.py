"""发布门禁链（详设 5.6、㉖；API 契约 PB-01 的 gates、7.14 GateResult）。

平台自带四道：数据绑定（可降级）、确定性执行契约、求解契约（静态检查）、知识包结构（脚本绑定、入参形态、
文档元数据、发布树安全）；包声明的门禁（on 含 publish，`services/packs/extensions.publish_gates`）按包排在
后面。证据出处与流程关卡随证据源、发布节点接进来。
"""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path

from ..workspace.errors import WorkspaceError
from .spi import ReleaseSource

# 渲染时才能发现的结构问题：与发布同口径，按降级发布渲染一次（数据绑定单独成一道门禁）
_RENDER_CODES = (
    "script_binding_conflict", "script_argument_shape", "script_output_unverified", "relation_structure_invalid",
)
_PLATFORM = {"kind": "platform", "label": "平台"}


def render_findings(src: ReleaseSource) -> list[dict]:
    from .ontology_package import ADAPTER

    with tempfile.TemporaryDirectory(prefix="onto-gate-") as scratch:
        try:
            preview_source = dataclasses.replace(src, allow_unbound=True, binding=None, draft=True)
            ADAPTER.render(preview_source, Path(scratch) / "check.zip")
        except WorkspaceError as exc:
            if exc.code.startswith(("solver_", "deterministic_")):
                return []  # 受管执行契约问题由各自的专门门禁报，避免在知识包结构中重复
            code = exc.code if exc.code in _RENDER_CODES else "package_render_failed"
            problems = (exc.details or {}).get("problems") if code == "relation_structure_invalid" else None
            if problems:
                # 关系结构逐条：哪个对象、第几行、什么问题（界面按对象列，路径只用来打开文档）
                return [{
                    "code": code, "level": "error", "message": item["message"], "path": item["path"],
                    "line": item.get("line"),
                    "target": {"kind": "object", "id": f"object:{item['object']}",
                               "key": item["object"], "name": item["object"]},
                } for item in problems]
            finding = {"code": code, "level": "error", "message": str(exc)}
            if code in _RENDER_CODES and (exc.details or {}).get("path"):
                finding["path"] = exc.details["path"]  # 脚本输出未验证：指到脚本文件
            return [finding]
    return []


def _binding_gate(issues: list[dict], objects: dict | None = None) -> dict:
    return {"id": "data_binding", "order": 1, "title": "数据绑定提示", "source": _PLATFORM,
            "status": "warn" if issues else "pass", "summary": "物理映射由评测端独立生成",
            "blocking": False, "degradable": False, "findings": [
                {"code": item["kind"], "message": item["message"], "level": "warning"} for item in issues
            ], "action": None}


def _solver_gate(solver: dict) -> dict | None:
    """求解契约静态检查；端到端验证在发布后的独立评测里做，发布时只要确认（ADR-0098）。"""
    if not solver.get("enabled"):
        return None
    findings = [{"level": "error", **item} for item in solver.get("findings") or []]
    if findings:
        status, summary = "fail", findings[0]["message"]
    else:
        status, summary = "pass", "求解契约静态检查通过"
    return {
        "id": "solver_contract", "order": 2, "title": "求解契约", "source": _PLATFORM,
        "status": status, "summary": summary, "blocking": bool(findings), "degradable": False,
        "findings": findings, "action": None,
        "requires_acknowledgement": bool(solver.get("requires_validation_after_publish")),
    }


def _structure_summary(findings: list[dict]) -> str:
    if not findings:
        return "脚本绑定、入参形态、文档元数据与 consumer 导入规则都通过"
    first = findings[0]
    name = (first.get("target") or {}).get("name")
    if len(findings) == 1:
        return f"「{name}」{first['message']}" if name else first["message"]
    if all(item.get("code") == "relation_structure_invalid" for item in findings):
        return f"{len(findings)} 处对象关系写法有误，consumer 导入会拒绝"
    return f"{len(findings)} 个问题，consumer 导入会拒绝"


def _deterministic_gate(deterministic: dict) -> dict | None:
    if not deterministic.get("enabled") and not deterministic.get("findings"):
        return None
    findings = [{"level": "error", **item} for item in deterministic.get("findings") or []]
    return {
        "id": "deterministic_contract", "order": 2, "title": "确定性执行契约", "source": _PLATFORM,
        "status": "fail" if findings else "pass",
        "summary": findings[0]["message"] if findings else "确定性 Operation 的 Parser、Handler 和 Schema 检查通过",
        "blocking": bool(findings), "degradable": False, "findings": findings, "action": None,
    }


def _structure_gate(findings: list[dict], order: int) -> dict:
    return {
        "id": "package_structure", "order": order, "title": "知识包结构", "source": _PLATFORM,
        "status": "fail" if findings else "pass",
        "summary": _structure_summary(findings),
        "blocking": bool(findings), "degradable": False, "findings": findings, "action": None,
    }


def _rule_check_gate(rule_check: dict | None, order: int) -> dict | None:
    """本体规则检查（M-01）：硬错误（错误级）挡发布且不可降级；警告与建议不挡发布但保留汇总。"""
    if rule_check is None:
        return None
    errors = rule_check.get("errors") or []
    warnings = rule_check.get("warnings") or []
    static_checks = rule_check.get("static_checks") or {}
    findings = [
        {
            "code": "ontology_check_failed",
            "level": "error",
            "message": f"{item['file']}：{item['message']}" if item.get("file") else item["message"],
            "path": item.get("path") or "",
        }
        for item in errors[:30]
    ] + [
        {
            "code": "ontology_check_warning",
            "level": "warning",
            "message": f"{item['file']}：{item['message']}" if item.get("file") else item["message"],
            "path": item.get("path") or "",
        }
        for item in warnings[:30]
    ]
    if errors:
        status, summary = "fail", f"规则检查发现 {len(errors)} 个错误，修复后才能发布"
    elif warnings:
        status, summary = "warn", f"规则检查无错误，有 {len(warnings)} 条警告（确认后可继续发布）"
    else:
        status, summary = "pass", "本体规则检查通过"
    return {
        "id": "rule_check", "order": order, "title": "规则检查", "source": _PLATFORM,
        "status": status, "summary": summary, "blocking": bool(errors), "degradable": False,
        "findings": findings, "action": None, "static_checks": static_checks,
    }


def _stages_gate(stages: dict | None) -> dict | None:
    """建模阶段（ADR-0098，与 develop 同规则）：缺阶段时才出现，挡发布、不能降级。"""
    if not stages or stages.get("ready", True):
        return None
    from .stages import CODE, message

    pending_reports = stages.get("pending_reports")
    text = message(stages["missing_stages"], pending_reports)
    only_pending_validate = bool(pending_reports) and [item["key"] for item in stages["missing_stages"]] == ["validate"]
    action = (
        {"type": "navigate", "page": "inbox", "params": {"report": pending_reports["report_id"]}, "label": "查看待处理报告"}
        if only_pending_validate
        else None
    )
    return {
        "id": "modeling_stages", "order": 1, "title": "质量检查" if only_pending_validate else "建模阶段",
        "source": _PLATFORM, "status": "fail", "summary": text, "blocking": True, "degradable": False,
        "findings": [{"code": CODE, "level": "error", "message": text}],
        "action": action, "missing_stages": stages["missing_stages"],
    }


def gate_chain(issues: list[dict], solver: dict, structure: list[dict], tree_error: dict | None = None,
               packs: list[dict] | None = None, stages: dict | None = None,
               deterministic: dict | None = None, objects: dict | None = None,
               rule_check: dict | None = None) -> list[dict]:
    stage_gate = _stages_gate(stages)
    chain = [stage_gate] if stage_gate else []
    chain.append({**_binding_gate(issues, objects), "order": len(chain) + 1})
    deterministic_gate = _deterministic_gate(deterministic or {})
    if deterministic_gate:
        chain.append({**deterministic_gate, "order": len(chain) + 1})
    solver_gate = _solver_gate(solver)
    if solver_gate:
        chain.append({**solver_gate, "order": len(chain) + 1})
    chain.append(_structure_gate([*([tree_error] if tree_error else []), *structure], len(chain) + 1))
    rules_gate = _rule_check_gate(rule_check, len(chain) + 1)
    if rules_gate:
        chain.append(rules_gate)
    for gate in packs or []:
        chain.append({**gate, "order": len(chain) + 1})
    return chain


def blocking(chain: list[dict], degrade: bool = False) -> list[dict]:
    """不通过的门禁；降级发布只放宽数据绑定。"""
    return [gate for gate in chain if gate["blocking"] and not (degrade and gate["degradable"])]
