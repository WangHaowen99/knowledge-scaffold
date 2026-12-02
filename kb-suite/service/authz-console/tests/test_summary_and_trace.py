from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from authz_console.app import create_app
from authz_console.config import Settings, resolve_backend_service_name
from authz_console.summary import parse_weknora_group, summarize_account_from_explains
from authz_console.trace import build_gateway_trace, build_login_trace, merge_traces

CONSOLE_HEADERS = {"X-Console-Request": "1"}


def _kb_catalog() -> list[dict[str, str]]:
    return [
        {"id": "wk_1", "name": "authzfx-l-main"},
        {"id": "wk_2", "name": "authzfx-f-shared"},
        {"id": "wk_3", "name": "authzfx-s-private"},
    ]


def test_parse_weknora_group_display_names() -> None:
    assert parse_weknora_group("authzfx-l 的访客组") == {
        "kind": "workspace",
        "workspace": "authzfx-l",
        "role": "访客",
    }
    assert parse_weknora_group(
        "authzfx-g · 只读及以上组（来源 authzfx-f）",
        "ext:wk/o1/s2/viewer",
    ) == {
        "kind": "shared_space",
        "channel": "kb_share",
        "org": "authzfx-g",
        "tier": "只读",
        "source": "authzfx-f",
    }
    assert parse_weknora_group("authzfx-g · 全部成员组", "ext:wk/o1/viewer") == {
        "kind": "shared_space",
        "channel": "agent_share",
        "org": "authzfx-g",
        "tier": "只读",
        "source": None,
    }
    # Fallback by group_id when display_name is absent
    assert parse_weknora_group(None, "ext:wk/o9/all") == {
        "kind": "shared_space",
        "channel": "agent_share",
        "org": "o9",
        "tier": "只读",
        "source": None,
    }
    assert parse_weknora_group(None, "ext:wk/o9/s3/editor") == {
        "kind": "shared_space",
        "channel": "kb_share",
        "org": "o9",
        "tier": "编辑",
        "source": "s3",
    }


def test_resolve_backend_service_name() -> None:
    assert resolve_backend_service_name("weknora", "https://weknora-adapter:8080") == "weknora-adapter"
    assert resolve_backend_service_name("weknora", "http://127.0.0.1:8080") == "weknora-adapter"
    assert resolve_backend_service_name("da", None) == "da-kb-adapter"
    assert resolve_backend_service_name("custom-kb", "https://custom-adapter:9000") == "custom-adapter"
    assert resolve_backend_service_name("custom-kb", None) == "custom-kb"


def test_summary_unlinked_account() -> None:
    result = summarize_account_from_explains(
        "u_nobody",
        linked=False,
        kb_catalog=_kb_catalog(),
        explain_by_kb={},
    )
    assert result["linked"] is False
    assert result["accessible_count"] == 0
    assert result["total_count"] == 3
    assert result["summary"] == "未关联 WeKnora 账号，没有任何库的权限"
    assert [row["highest_role"] for row in result["kbs"]] == ["无", "无", "无"]


def test_summary_linked_multiple_workspaces_and_shared_space() -> None:
    explains = {
        "wk_1": {
            "paths": [
                {
                    "role": "wk_visitor",
                    "role_name": "访客",
                    "via": "space_inherited",
                    "permissions": ["kb.view", "kb.retrieve"],
                    "steps": [
                        {"kind": "subject", "id": "u_li"},
                        {"kind": "link", "id": "ext:wk/u_li"},
                        {"kind": "group", "id": "ext:wk/t1/visitor", "display_name": "authzfx-l 的访客组"},
                    ],
                }
            ]
        },
        "wk_2": {
            "paths": [
                {
                    "role": "wk_share_viewer",
                    "role_name": "只读",
                    "via": "direct",
                    "permissions": ["kb.view", "kb.retrieve"],
                    "steps": [
                        {"kind": "subject", "id": "u_li"},
                        {"kind": "group", "id": "ext:wk/o1/s2/viewer", "display_name": "authzfx-g · 只读及以上组（来源 authzfx-f）"},
                    ],
                }
            ]
        },
        "wk_3": {
            "paths": [
                {
                    "role": "wk_editor",
                    "role_name": "编辑",
                    "via": "space_inherited",
                    "permissions": ["kb.view", "kb.retrieve", "kb.export"],
                    "steps": [
                        {"kind": "group", "id": "ext:wk/t3/editor", "display_name": "authzfx-s 的编辑组"},
                    ],
                },
                {
                    "role": "wk_creator",
                    "role_name": "创建者",
                    "via": "direct",
                    "permissions": ["kb.view", "kb.retrieve", "kb.export", "kb.write", "kb.configure", "kb.delete"],
                    "steps": [
                        {"kind": "subject", "id": "u_li"},
                    ],
                },
            ]
        },
    }
    result = summarize_account_from_explains(
        "u_li",
        linked=True,
        kb_catalog=_kb_catalog(),
        explain_by_kb=explains,
    )
    assert result["accessible_count"] == 3
    assert result["total_count"] == 3
    assert "authzfx-l：访客" in result["summary"]
    assert "authzfx-s：编辑" in result["summary"]
    assert "经共享空间 authzfx-g：库共享最高只读（来源 authzfx-f）" in result["summary"]
    assert "可访问 3/3 个库" in result["summary"]
    roles_by_kb = {row["kb_id"]: row["highest_role"] for row in result["kbs"]}
    assert roles_by_kb == {"wk_1": "访客", "wk_2": "只读", "wk_3": "创建者"}


def test_summary_merges_shared_space_kb_and_agent_channels() -> None:
    explains = {
        "wk_1": {
            "paths": [
                {
                    "role": "wk_editor",
                    "role_name": "编辑",
                    "via": "space_inherited",
                    "permissions": ["kb.view", "kb.retrieve", "kb.write"],
                    "steps": [
                        {"kind": "group", "id": "ext:wk/t1/editor", "display_name": "authzfx-l 的编辑组"},
                    ],
                }
            ]
        },
        "wk_2": {
            "paths": [
                {
                    "role": "wk_share_editor",
                    "role_name": "编辑",
                    "via": "direct",
                    "permissions": ["kb.view", "kb.retrieve", "kb.write"],
                    "steps": [
                        {
                            "kind": "group",
                            "id": "ext:wk/o1/s2/editor",
                            "display_name": "authzfx-g · 编辑及以上组（来源 authzfx-f）",
                        }
                    ],
                }
            ]
        },
        "wk_3": {
            "paths": [
                {
                    "role": "wk_share_viewer",
                    "role_name": "只读",
                    "via": "direct",
                    "permissions": ["kb.view", "kb.retrieve"],
                    "steps": [
                        {
                            "kind": "group",
                            "id": "ext:wk/o1/viewer",
                            "display_name": "authzfx-g · 全部成员组",
                        }
                    ],
                }
            ]
        },
    }
    result = summarize_account_from_explains(
        "u_chen",
        linked=True,
        kb_catalog=_kb_catalog(),
        explain_by_kb=explains,
    )
    assert result["summary"].count("经共享空间 authzfx-g") == 1
    assert (
        result["summary"]
        == "authzfx-l：编辑 · 经共享空间 authzfx-g：库共享最高编辑（来源 authzfx-f）、共享智能体只读 · 可访问 3/3 个库"
    )


def test_trace_401_without_user_token() -> None:
    trace = build_gateway_trace(
        action_title="读取知识库 wk_1",
        method="GET",
        path="/v1/kbs/wk_1",
        gateway_mode="enforce",
        identity={"mode": "anonymous", "username": None},
        backend_id="weknora",
        backend_label="WeKnora",
        backend_type="weknora",
        backend_authz=True,
        http_status=401,
        error_code="end_user_token_required",
        access_logs=[
            {
                "endpoint": "unauthenticated",
                "action": "kb.view",
                "resource_type": "kb",
                "resource_id": "wk_1",
                "decision": None,
            }
        ],
        admin_configured=True,
        request_id="console-req-401",
    )
    assert trace["blocked"] is True
    assert trace["blocked_at"] == "gateway"
    assert trace["inferred"] is False
    # No JWKS step when anonymous; has unauthenticated record and gateway block; does not reach backend
    pairs = [(s["from"], s["to"]) for s in trace["steps"]]
    assert ("gateway", "auth_server") not in pairs
    assert ("gateway", "authz") in pairs
    assert ("gateway", "backend:weknora") not in pairs
    assert trace["steps"][-1]["status"] == "blocked"


def test_trace_404_denied_in_enforce() -> None:
    trace = build_gateway_trace(
        action_title="读取知识库 wk_secret",
        method="GET",
        path="/v1/kbs/wk_secret",
        gateway_mode="enforce",
        identity={"mode": "user", "username": "u_li"},
        backend_id="weknora",
        backend_label="WeKnora",
        backend_type="weknora",
        backend_authz=True,
        http_status=404,
        error_code="not_found",
        access_logs=[
            {
                "endpoint": "evaluation",
                "subject_id": "u_li",
                "action": "kb.view",
                "resource_type": "kb",
                "resource_id": "wk_secret",
                "decision": False,
            }
        ],
        admin_configured=True,
        request_id="console-req-404",
    )
    assert trace["blocked"] is True
    assert trace["blocked_at"] == "gateway"
    pairs = [(s["from"], s["to"]) for s in trace["steps"]]
    assert ("gateway", "auth_server") in pairs
    assert ("gateway", "authz") in pairs
    assert ("authz", "openfga") in pairs
    assert ("gateway", "backend:weknora") not in pairs
    assert any("拒绝" in s["result"] for s in trace["steps"])


def test_trace_2xx_allowed_reaches_weknora() -> None:
    trace = build_gateway_trace(
        action_title="检索知识库 wk_2",
        method="POST",
        path="/v1/search",
        gateway_mode="enforce",
        identity={"mode": "user", "username": "u_li"},
        backend_id="weknora",
        backend_label="WeKnora",
        backend_type="weknora",
        backend_authz=True,
        http_status=200,
        access_logs=[
            {
                "endpoint": "evaluation",
                "subject_id": "u_li",
                "action": "kb.retrieve",
                "resource_type": "kb",
                "resource_id": "wk_2",
                "decision": True,
            }
        ],
        admin_configured=True,
        request_id="console-req-200",
    )
    assert trace["blocked"] is False
    assert trace["blocked_at"] is None
    pairs = [(s["from"], s["to"]) for s in trace["steps"]]
    assert pairs == [
        ("console", "gateway"),
        ("gateway", "auth_server"),
        ("gateway", "authz"),
        ("authz", "openfga"),
        ("gateway", "backend:weknora"),
        ("backend:weknora", "weknora"),
    ]
    assert trace["steps"][1]["dashed"] is True
    assert "判定 u_li 能否检索 wk_2" in trace["steps"][2]["label"]


def test_trace_without_admin_key_marks_inferred() -> None:
    trace = build_gateway_trace(
        action_title="读取知识库 wk_1",
        method="GET",
        path="/v1/kbs/wk_1",
        gateway_mode="enforce",
        identity={"mode": "user", "username": "u_li"},
        backend_id="weknora",
        backend_label="WeKnora",
        backend_type="weknora",
        backend_authz=True,
        http_status=200,
        access_logs=[],
        admin_configured=False,
        request_id="console-req-noadmin",
    )
    assert trace["inferred"] is True
    assert trace["note"] == "未配置访问记录查询，判定步骤是推断的"
    assert trace["blocked"] is False
    assert any("推断" in s["label"] for s in trace["steps"])


def test_login_and_merge_traces() -> None:
    login_trace = build_login_trace(mode="user", username="u_li", ok=True, gateway_mode="enforce")
    assert login_trace["steps"][0]["from"] == "console"
    assert login_trace["steps"][0]["to"] == "auth_server"

    req1 = build_gateway_trace(
        action_title="请求 1：库详情",
        request_title="请求 1：库详情",
        method="GET",
        path="/v1/kbs/wk_1",
        gateway_mode="enforce",
        identity={"mode": "user", "username": "u_li"},
        backend_id="weknora",
        backend_label="WeKnora",
        backend_type="weknora",
        backend_authz=True,
        http_status=200,
        access_logs=[
            {
                "endpoint": "evaluation",
                "subject_id": "u_li",
                "action": "kb.meta",
                "resource_type": "kb",
                "resource_id": "wk_1",
                "decision": True,
            }
        ],
        admin_configured=True,
        request_id="req-1",
    )
    req2 = build_gateway_trace(
        action_title="请求 2：文档列表",
        request_title="请求 2：文档列表",
        method="GET",
        path="/v1/kbs/wk_1/documents",
        gateway_mode="enforce",
        identity={"mode": "user", "username": "u_li"},
        backend_id="weknora",
        backend_label="WeKnora",
        backend_type="weknora",
        backend_authz=True,
        http_status=200,
        access_logs=[
            {
                "endpoint": "evaluation",
                "subject_id": "u_li",
                "action": "kb.view",
                "resource_type": "kb",
                "resource_id": "wk_1",
                "decision": True,
            }
        ],
        admin_configured=True,
        request_id="req-2",
        start_from_gateway=True,
    )
    merged = merge_traces(action_title="读取知识库 wk_1", traces=[req1, req2])
    assert len(merged["steps"]) == 11
    assert [s["step"] for s in merged["steps"]] == list(range(1, 12))
    assert merged["steps"][0]["request_title"] == "请求 1：库详情"
    assert "元信息" in merged["steps"][2]["label"]
    assert merged["steps"][4]["label"] == "转发请求"
    assert merged["steps"][4]["result"] == ""
    assert merged["steps"][5]["label"] == "调用 WeKnora 接口"
    assert merged["steps"][5]["result"] == "HTTP 200"
    assert merged["steps"][6]["request_title"] == "请求 2：文档列表"
    assert merged["steps"][6]["from"] == "gateway"
    assert "查看" in merged["steps"][7]["label"]


def test_presets_summary_endpoint_caching_and_unconfigured(tmp_path: Path) -> None:
    accounts_file = tmp_path / "accounts.json"
    accounts_file.write_text(
        json.dumps([{"username": "u_li", "password": secrets.token_hex(8), "label": "u_li"}]),
        encoding="utf-8",
    )
    os.chmod(accounts_file, 0o600)

    # 1. Without admin key
    settings_no_admin = Settings(
        gateway_url="https://gateway.example.com",
        gateway_key=SecretStr("gw-key"),
        preset_accounts_file=str(accounts_file),
    )
    app_no_admin = create_app(settings=settings_no_admin, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={})))
    with TestClient(app_no_admin, base_url="http://localhost") as client:
        resp = client.get("/api/identity/presets-summary")
        assert resp.status_code == 200
        data = resp.json()
        assert data["configured"] is False
        assert data["accounts"]["u_li"]["summary"] == "未配置，无法预先查看"

    # 2. With admin key + adapter catalog, verify 60s cache
    explain_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal explain_calls
        if request.url.host == "adapter.example.com" and request.url.path == "/v1/kbs":
            return httpx.Response(200, json={"items": [{"id": "wk_1", "name": "示例库"}]})
        if request.url.host == "authz.example.com" and request.url.path == "/admin/v1/links":
            return httpx.Response(200, json=[{"id": "l1", "platform_user": "u_li", "external_user": "ext:wk/u_li"}])
        if request.url.host == "authz.example.com" and request.url.path == "/admin/v1/explain":
            explain_calls += 1
            return httpx.Response(
                200,
                json={
                    "paths": [
                        {
                            "role": "wk_visitor",
                            "role_name": "访客",
                            "via": "space_inherited",
                            "permissions": ["kb.view", "kb.retrieve"],
                            "steps": [
                                {"kind": "group", "id": "ext:wk/t1/visitor", "display_name": "authzfx-l 的访客组"}
                            ],
                        }
                    ]
                },
            )
        return httpx.Response(404)

    settings_with_admin = Settings(
        gateway_url="https://gateway.example.com",
        gateway_key=SecretStr("gw-key"),
        authz_url="https://authz.example.com",
        authz_admin_key=SecretStr("admin-key"),
        weknora_adapter_url="https://adapter.example.com",
        weknora_adapter_key=SecretStr("adapter-key"),
        preset_accounts_file=str(accounts_file),
    )
    app_with_admin = create_app(settings=settings_with_admin, transport=httpx.MockTransport(handler))
    with TestClient(app_with_admin, base_url="http://localhost") as client:
        r1 = client.get("/api/identity/presets-summary")
        r2 = client.get("/api/identity/presets-summary")
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert explain_calls == 1
        assert "authzfx-l：访客" in r1.json()["accounts"]["u_li"]["summary"]
