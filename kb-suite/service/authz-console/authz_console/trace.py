"""Pure helpers for constructing real request flow traces for the architecture diagram."""

from __future__ import annotations

from typing import Any

ACTION_LABELS: dict[str, str] = {
    "kb.view": "查看",
    "kb.retrieve": "检索",
    "kb.export": "下载",
    "kb.write": "写入",
    "kb.configure": "修改配置",
    "kb.delete": "删除",
    "kb.create": "创建知识库",
    "kb.meta": "元信息",
}


def _action_label(action: str | None) -> str:
    if not action:
        return "访问"
    return ACTION_LABELS.get(action, action)


def _format_subject(row: dict[str, Any], fallback: str | None = None) -> str:
    sid = row.get("subject_id")
    if isinstance(sid, str) and sid:
        return sid
    return fallback or "未知主体"


def _format_resource(row: dict[str, Any]) -> str:
    rtype = row.get("resource_type") or ""
    rid = row.get("resource_id")
    if rid:
        return str(rid)
    if rtype == "kb":
        return "知识库"
    return str(rtype or "资源")


def _format_log_result(row: dict[str, Any]) -> tuple[str, str]:
    endpoint = row.get("endpoint")
    if endpoint == "unauthenticated":
        return "已记录未带令牌", "ok"
    decision = row.get("decision")
    if decision is True:
        return "允许", "ok"
    if decision is False:
        return "拒绝", "blocked"
    result_count = row.get("result_count")
    if isinstance(result_count, int):
        return f"结果 {result_count} 个库", "ok"
    return "已完成", "ok"


def build_login_trace(
    *,
    mode: str,
    username: str | None,
    ok: bool,
    detail: str | None = None,
    gateway_mode: str | None = None,
) -> dict[str, Any]:
    """Build trace for identity switching / auth-server login."""
    if mode == "anonymous":
        return {
            "request_id": None,
            "action_title": "切换为不带用户令牌",
            "gateway_mode": gateway_mode,
            "backend_id": None,
            "blocked": False,
            "blocked_at": None,
            "inferred": False,
            "note": "未请求 auth-server，后续调用 kb-gateway 仅携带服务密钥。",
            "steps": [
                {
                    "step": 1,
                    "from": "console",
                    "to": "console",
                    "label": "清空当前用户令牌，切换为不带用户令牌模式",
                    "result": "已生效",
                    "status": "ok",
                    "dashed": False,
                }
            ],
        }

    target_user = username or "用户"
    return {
        "request_id": None,
        "action_title": f"登录平台账号 {target_user}",
        "gateway_mode": gateway_mode,
        "backend_id": None,
        "blocked": not ok,
        "blocked_at": "auth_server" if not ok else None,
        "inferred": False,
        "note": None,
        "steps": [
            {
                "step": 1,
                "from": "console",
                "to": "auth_server",
                "label": f"向 auth-server 申请 {target_user} 的用户令牌",
                "result": "签发成功" if ok else (detail or "登录失败"),
                "status": "ok" if ok else "blocked",
                "dashed": False,
            }
        ],
    }


def build_gateway_trace(
    *,
    action_title: str,
    method: str,
    path: str,
    gateway_mode: str | None,
    identity: dict[str, Any],
    backend_id: str | None,
    backend_label: str | None = None,
    backend_service_name: str | None = None,
    backend_type: str | None = None,
    backend_authz: bool = False,
    http_status: int,
    error_code: str | None = None,
    unavailable_code: str | None = None,
    access_logs: list[dict[str, Any]] | None = None,
    admin_configured: bool = True,
    request_id: str | None = None,
    request_title: str | None = None,
    start_from_gateway: bool = False,
) -> dict[str, Any]:
    """Build step-by-step call trace from real gateway HTTP outcome and authz access-log entries."""
    steps: list[dict[str, Any]] = []
    with_user = identity.get("mode") == "user" and bool(identity.get("username"))
    username = identity.get("username") if with_user else None
    mode = gateway_mode or "unknown"
    logs = list(access_logs or [])

    def add_step(
        src: str,
        dst: str,
        label: str,
        result: str,
        *,
        status: str = "ok",
        dashed: bool = False,
    ) -> None:
        step_entry: dict[str, Any] = {
            "step": len(steps) + 1,
            "from": src,
            "to": dst,
            "label": label,
            "result": result,
            "status": status,
            "dashed": dashed,
        }
        if request_title:
            step_entry["request_title"] = request_title
        steps.append(step_entry)

    # 1. Caller -> kb-gateway (or continuation from gateway on multi-request ops)
    if start_from_gateway:
        add_step("gateway", "gateway", f"{method} {path}", "继续处理", status="ok")
    else:
        caller_result = f"携带用户令牌（{username}）" if with_user else "不带用户令牌（仅服务密钥）"
        add_step("console", "gateway", f"{method} {path}", caller_result, status="ok")

    # 2. JWKS verification (dashed) when token is present and mode != off
    if with_user and mode != "off" and not start_from_gateway:
        if http_status == 401 and error_code == "auth":
            add_step(
                "gateway",
                "auth_server",
                "验签（公钥缓存）",
                "令牌验签失败（401）",
                status="blocked",
                dashed=True,
            )
            return {
                "request_id": request_id,
                "action_title": action_title,
                "gateway_mode": gateway_mode,
                "backend_id": backend_id,
                "blocked": True,
                "blocked_at": "gateway",
                "inferred": False,
                "note": None,
                "steps": steps,
            }
        add_step(
            "gateway",
            "auth_server",
            "验签（公钥缓存）",
            "验签通过",
            status="cached",
            dashed=True,
        )

    inferred = False
    note: str | None = None
    has_denied_log = False

    # 3. Gateway -> authz -> OpenFGA
    if logs:
        for row in logs:
            endpoint = row.get("endpoint")
            action_cn = _action_label(row.get("action"))
            res_text = _format_resource(row)
            subj_text = _format_subject(row, username)
            result_text, row_status = _format_log_result(row)
            if row.get("decision") is False:
                has_denied_log = True

            if endpoint == "unauthenticated":
                add_step(
                    "gateway",
                    "authz",
                    f"记录未带令牌访问（{action_cn} {res_text}）",
                    result_text,
                    status="ok",
                )
            elif endpoint == "search":
                add_step(
                    "gateway",
                    "authz",
                    f"查询 {subj_text} 可{action_cn}的知识库",
                    result_text,
                    status=row_status,
                )
                add_step(
                    "authz",
                    "openfga",
                    f"OpenFGA 检索 {subj_text} 的可见知识库",
                    result_text,
                    status=row_status,
                )
            else:
                add_step(
                    "gateway",
                    "authz",
                    f"判定 {subj_text} 能否{action_cn} {res_text}",
                    result_text,
                    status=row_status,
                )
                add_step(
                    "authz",
                    "openfga",
                    f"OpenFGA 校验关系（{action_cn} {res_text}）",
                    result_text,
                    status=row_status,
                )
    elif not admin_configured and mode != "off" and backend_authz:
        inferred = True
        note = "未配置访问记录查询，判定步骤是推断的"
        if with_user:
            inferred_denied = http_status == 404 and mode == "enforce"
            inferred_unavailable = http_status == 503 and error_code == "authz_unavailable"
            if inferred_unavailable:
                add_step(
                    "gateway",
                    "authz",
                    f"请求权限判定（推断：{username}）",
                    "权限服务不可用（503）",
                    status="blocked",
                )
            else:
                res_label = "推断：拒绝" if inferred_denied else "推断：允许"
                st = "blocked" if inferred_denied else "inferred"
                add_step("gateway", "authz", f"请求权限判定（推断：{username}）", res_label, status=st)
                add_step("authz", "openfga", "OpenFGA 关系判定（推断）", res_label, status=st)
    elif http_status == 503 and error_code == "authz_unavailable":
        add_step(
            "gateway",
            "authz",
            "请求权限判定",
            "权限服务不可用（503）",
            status="blocked",
        )

    # 4. Determine whether request stopped at gateway or reached backend
    effective_code = error_code or unavailable_code
    stopped_at_gateway = False
    gateway_stop_reason: str | None = None

    inferred_enforce_deny = inferred and mode == "enforce" and backend_authz
    if http_status == 401 and effective_code == "end_user_token_required":
        stopped_at_gateway = True
        gateway_stop_reason = "enforce 模式缺少用户令牌，网关拦截（401）"
    elif unavailable_code == "end_user_token_required":
        stopped_at_gateway = True
        gateway_stop_reason = "enforce 模式缺少用户令牌，网关已跳过受保护后端（401）"
    elif http_status == 401 and effective_code == "auth":
        stopped_at_gateway = True
        gateway_stop_reason = "认证失败，网关拦截（401）"
    elif http_status == 503 and effective_code == "authz_unavailable":
        stopped_at_gateway = True
        gateway_stop_reason = "权限服务不可用，网关拦截（503）"
    elif http_status == 404 and (has_denied_log or inferred_enforce_deny):
        stopped_at_gateway = True
        gateway_stop_reason = "权限拒绝，网关在 enforce 模式下返回 404"
    elif http_status == 403 and effective_code == "create_in_backend_ui":
        stopped_at_gateway = True
        gateway_stop_reason = "enforce 模式禁止经网关建库，网关拦截（403）"

    if stopped_at_gateway:
        add_step(
            "gateway",
            "gateway",
            "网关拦截，未转发到知识后端",
            gateway_stop_reason or f"HTTP {http_status}",
            status="blocked",
        )
        return {
            "request_id": request_id,
            "action_title": action_title,
            "gateway_mode": gateway_mode,
            "backend_id": backend_id,
            "blocked": True,
            "blocked_at": "gateway",
            "inferred": inferred,
            "note": note,
            "steps": steps,
        }

    # 5. Reached backend adapter (and WeKnora if applicable)
    if backend_id:
        adapter_node = f"backend:{backend_id}"
        adapter_ok = 200 <= http_status < 400
        if backend_type == "weknora":
            add_step(
                "gateway",
                adapter_node,
                "转发请求",
                "",
                status="ok" if adapter_ok else "blocked",
            )
            add_step(
                adapter_node,
                "weknora",
                "调用 WeKnora 接口",
                f"HTTP {http_status}" if adapter_ok else f"返回错误（HTTP {http_status}）",
                status="ok" if adapter_ok else "blocked",
            )
            return {
                "request_id": request_id,
                "action_title": action_title,
                "gateway_mode": gateway_mode,
                "backend_id": backend_id,
                "blocked": not adapter_ok,
                "blocked_at": None if adapter_ok else "weknora",
                "inferred": inferred,
                "note": note,
                "steps": steps,
            }
        add_step(
            "gateway",
            adapter_node,
            "转发请求",
            f"HTTP {http_status}",
            status="ok" if adapter_ok else "blocked",
        )
        return {
            "request_id": request_id,
            "action_title": action_title,
            "gateway_mode": gateway_mode,
            "backend_id": backend_id,
            "blocked": not adapter_ok,
            "blocked_at": None if adapter_ok else adapter_node,
            "inferred": inferred,
            "note": note,
            "steps": steps,
        }

    # Cross-backend request (e.g. global search without specific backend_id)
    ok = 200 <= http_status < 400
    add_step(
        "gateway",
        "console",
        "网关汇总结果并返回",
        f"HTTP {http_status}",
        status="ok" if ok else "blocked",
    )
    return {
        "request_id": request_id,
        "action_title": action_title,
        "gateway_mode": gateway_mode,
        "backend_id": backend_id,
        "blocked": not ok,
        "blocked_at": None if ok else "gateway",
        "inferred": inferred,
        "note": note,
        "steps": steps,
    }


def merge_traces(
    *,
    action_title: str,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    """Combine multiple sequential traces (e.g. write-test upload + delete) into one timeline."""
    valid = [t for t in traces if t]
    if not valid:
        return {
            "request_id": None,
            "action_title": action_title,
            "gateway_mode": None,
            "backend_id": None,
            "blocked": False,
            "blocked_at": None,
            "inferred": False,
            "note": None,
            "steps": [],
        }
    if len(valid) == 1:
        return {**valid[0], "action_title": action_title}

    merged_steps: list[dict[str, Any]] = []
    for req_idx, trace in enumerate(valid, start=1):
        req_title = trace.get("request_title") or trace.get("action_title")
        for step in trace.get("steps") or []:
            step_out = {**step, "step": len(merged_steps) + 1, "request_index": req_idx}
            if step_out.get("request_title") is None and req_title:
                step_out["request_title"] = req_title
            merged_steps.append(step_out)

    last = valid[-1]
    notes = [t["note"] for t in valid if t.get("note")]
    return {
        "request_id": last.get("request_id"),
        "action_title": action_title,
        "gateway_mode": last.get("gateway_mode"),
        "backend_id": last.get("backend_id"),
        "blocked": any(bool(t.get("blocked")) for t in valid),
        "blocked_at": next((t.get("blocked_at") for t in valid if t.get("blocked")), None),
        "inferred": any(bool(t.get("inferred")) for t in valid),
        "note": "；".join(dict.fromkeys(notes)) if notes else None,
        "steps": merged_steps,
    }
