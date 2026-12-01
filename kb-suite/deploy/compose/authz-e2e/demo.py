"""Probe one step of the local synthetic authorization demo without printing secrets."""

import argparse
import ipaddress
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from console.scenario import BASELINE, LIBRARIES, expected_libraries

ACCOUNTS = tuple(BASELINE)
QUERY = "差旅住宿标准"


class DemoError(Exception):
    pass


def open_private(path):
    stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK))
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
        stream.close()
        raise DemoError("输入文件必须由当前用户持有，且为 0600 的普通文件。")
    return stream


def load_env(path):
    with open_private(path) as stream:
        return {
            key: value.strip().strip("'\"")
            for line in stream
            if line.strip() and not line.lstrip().startswith("#")
            for key, value in [line.rstrip().split("=", 1)]
        }


def local_port(env, name, default):
    value = int(env.get(name, default))
    if not 1 <= value <= 65535:
        raise DemoError("测试端口无效。")
    return f"http://127.0.0.1:{value}"


def checkout_fixture(path):
    with open_private(path) as stream:
        fixture = json.load(stream)
    origin = urlsplit(fixture["origin"])
    loopback = origin.hostname == "localhost" or ipaddress.ip_address(origin.hostname or "").is_loopback
    if not loopback or fixture["phase"] not in {"all", "baseline"}:
        raise DemoError("必须使用本机场景的 all 或 baseline 阶段。")
    mapping = {logical: f"wk_{fixture['libraries'][logical]}" for logical in sorted(LIBRARIES)}
    return fixture["phase"], mapping


def sync_status(http, adapter, env):
    response = http.get(
        f"{adapter}/v1/authz-sync/status", headers={"Authorization": f"Bearer {env['WEKNORA_ADAPTER_KEY']}"}
    )
    print(f"sync status HTTP {response.status_code}")
    if not response.is_success:
        raise DemoError("无法读取同步状态。")
    body = response.json()
    latest = body.get("latest") or {}
    comparison = latest.get("comparison") or {}
    print(json.dumps(body, ensure_ascii=False, sort_keys=True))
    finished = latest.get("finished_at")
    max_age = max(90, 2 * float(env.get("WEKNORA_AUTHZ_SYNC_SECONDS", 30)))
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(finished)).total_seconds() if finished else None
    if (
        not body.get("enabled")
        or latest.get("error")
        or comparison.get("differences") != 0
        or not comparison.get("total")
        or age is None
        or not 0 <= age <= max_age
    ):
        raise DemoError("最近一轮必须足够新、成功完成，且有效比对数大于零、差异为零。")


def user_token(http, auth, env, account):
    response = http.post(
        f"{auth}/token",
        data={"grant_type": "password", "username": account, "password": env[f"E2E_PASSWORD_{account.upper()}"]},
    )
    print(f"{account} token HTTP {response.status_code}")
    if not response.is_success:
        raise DemoError("获取测试账号令牌失败。")
    return response.json()["access_token"]


def mcp_list(http, gateway, headers):
    headers = headers | {"Accept": "application/json, text/event-stream"}
    endpoint = f"{gateway}/mcp/"
    initial = http.post(
        endpoint,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "authz-e2e", "version": "1"},
            },
        },
    )
    if not initial.is_success:
        return initial.status_code, None
    headers["MCP-Protocol-Version"] = initial.json()["result"]["protocolVersion"]
    session = initial.headers.get("Mcp-Session-Id")
    if session:
        headers["Mcp-Session-Id"] = session
    ready = http.post(endpoint, headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    if not ready.is_success:
        return ready.status_code, None
    response = http.post(
        endpoint,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "list_knowledge_bases", "arguments": {}},
        },
    )
    if not response.is_success:
        return response.status_code, None
    result = response.json().get("result", {})
    if result.get("isError") or not result.get("content"):
        return response.status_code, None
    return response.status_code, json.loads(result["content"][0]["text"])


def logical_names(items, reverse):
    return sorted(reverse.get(item["id"], "<unknown-kb>") for item in items)


def probe(http, gateway, headers, account, libraries, expected, outage):
    reverse = {identifier: logical for logical, identifier in libraries.items()}
    response = http.get(f"{gateway}/v1/kbs", headers=headers)
    listed = logical_names(response.json()["items"], reverse) if response.is_success else []
    detail_statuses = {
        logical: http.get(f"{gateway}/v1/kbs/{identifier}", headers=headers).status_code
        for logical, identifier in libraries.items()
    }
    search = http.post(
        f"{gateway}/v1/search",
        headers=headers,
        json={"query": QUERY, "kb_ids": list(libraries.values()), "include_wiki": False},
    )
    search_body = search.json() if search.is_success else {}
    hits = search_body.get("items", [])
    mcp_status, result = mcp_list(http, gateway, headers)
    mcp_names = (
        logical_names([item for backend in result["backends"] for item in backend["knowledge_bases"]], reverse)
        if result is not None
        else None
    )
    print(
        f"{account} list={response.status_code} {listed} details={detail_statuses} "
        f"search={search.status_code} hits={len(hits)} failed_backends={len(search_body.get('failed_backends', []))} "
        f"MCP={mcp_status} {mcp_names} expected={sorted(expected) if not outage else 'HTTP 503'}"
    )
    if outage:
        return {response.status_code, *detail_statuses.values(), search.status_code, mcp_status} == {503}
    return (
        response.status_code == search.status_code == mcp_status == 200
        and listed == mcp_names == sorted(expected)
        and all(code == (200 if logical in expected else 404) for logical, code in detail_statuses.items())
        and all(reverse.get(hit.get("kb_id")) in expected for hit in hits)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("status", "legacy", "shadow", "enforce", "outage"))
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    args = parser.parse_args()
    env = load_env(args.env_file)
    phase, libraries = checkout_fixture(args.fixture)
    auth = local_port(env, "E2E_AUTH_PORT", 18100)
    adapter = local_port(env, "E2E_ADAPTER_PORT", 18101)
    gateway = local_port(env, "E2E_GATEWAY_PORT", 18102)
    print(f"step={args.step} fixture_phase={phase}")
    with httpx.Client(trust_env=False, timeout=45) as http:
        if args.step != "outage":
            sync_status(http, adapter, env)
        if args.step == "status":
            return 0
        service_headers = {"Authorization": f"Bearer {env['E2E_GATEWAY_KEY']}"}
        results = []
        legacy_ok = True
        if args.step in {"legacy", "enforce", "outage"}:
            legacy_ok = probe(http, gateway, service_headers, "no-user-token", libraries, set(LIBRARIES), False)
            print(f"no-user-token: {'matched' if legacy_ok else 'mismatch'}")
        if args.step == "legacy":
            results.append(legacy_ok)
        if args.step != "legacy":
            for account in ACCOUNTS:
                headers = service_headers | {"X-End-User-Token": f"Bearer {user_token(http, auth, env, account)}"}
                expected = expected_libraries(account, phase) if args.step == "enforce" else set(LIBRARIES)
                results.append(probe(http, gateway, headers, account, libraries, expected, args.step == "outage"))
        print(f"result: {sum(results)}/{len(results)} matched")
        return int(not legacy_ok or not all(results))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, TypeError, KeyError, httpx.HTTPError) as error:
        raise SystemExit(f"演示未完成：{type(error).__name__}") from None
