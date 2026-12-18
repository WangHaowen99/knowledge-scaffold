"""Deployment-wide model settings, independent of tenant permissions and legacy synchronization."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .enterprise_schemas import (
    ModelSettingsView, ProbeResult, WeKnoraModelPutRequest, WeKnoraModelTestRequest,
)
from .manager import Actor, require_actor


def require_platform_admin(actor: Actor = Depends(require_actor)) -> None:
    if not actor.platform_admin:
        raise HTTPException(403, "只有平台知识管理员可以配置 WeKnora 模型。")


settings_router = APIRouter(prefix="/weknora-settings", dependencies=[Depends(require_platform_admin)])
_SECRET = re.compile(r"(?i)api[_ -]?key|token|authorization|password|secret")
_CREDENTIAL = re.compile(
    r"""(?i)\bbearer\s+[^\s,;"']+|\bsk-[\w-]+|(?:api[_ -]?key|token|authorization|password|secret)"""
    r"""["']?\s*[:=]\s*(?:bearer\s+)?(?:"[^"]*"|'[^']*'|[^\s,;}]+)"""
)


def _redact(value, secrets: list[str]):
    # The adapter already masks credentials. Also guard against echoed inputs in diagnostics.
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "******")
        return _CREDENTIAL.sub("******", value)
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value]
    if isinstance(value, dict):
        return {_redact(k, secrets): _redact(v, secrets) for k, v in value.items() if not _SECRET.search(k)}
    return value


async def _proxy(request: Request, method: str, body: dict | None = None) -> JSONResponse:
    runtime = request.app.state.runtime
    test = method == "POST"
    path = "/v1/settings/test" if test else "/v1/settings"
    response = await runtime.call_weknora_settings(method, path, body)
    if response.status_code == 504:
        raise HTTPException(504, "WeKnora 模型服务响应超时，请刷新后核对配置。")
    if response.status_code not in (200, 400, 422):
        raise HTTPException(502, "WeKnora 模型服务暂时不可用。")
    secrets = [runtime.settings.weknora_adapter_key.get_secret_value().strip()]
    if body:
        entries = [body] if test else body.values()
        secrets.extend(entry["api_key"] for entry in entries)
    try:
        data = response.json()
        if response.status_code != 200:
            raw = data.get("error") if isinstance(data, dict) else None
            if not isinstance(raw, dict):
                raise ValueError
            error = {}
            for key in ("message", "kind", "upstream_error"):
                if isinstance(raw.get(key), str):
                    error[key] = _redact(raw[key], secrets)
            error["code"] = "model_test_failed" if raw.get("code") == "model_test_failed" else "bad_request"
            message = error.get("message") or "模型参数无效，请检查后重试。"
            error["message"] = message
            upstream_error = error.get("upstream_error")
            if upstream_error and upstream_error not in message:
                message += " " + upstream_error
            return JSONResponse({"detail": message, "error": error}, status_code=response.status_code)
        if test:
            result = ProbeResult.model_validate(data, strict=True).model_dump()
            probes = [result]
        else:
            result = ModelSettingsView.model_validate(data, strict=True).model_dump(exclude_unset=True)
            probes = result.get("test_results", {}).values()
        for probe in probes:
            probe["error"] = _redact(probe.get("error"), secrets)
            probe["observations"] = _redact(probe.get("observations", {}), secrets)
        return JSONResponse(result)
    except (ValueError, RecursionError):
        raise HTTPException(502, "WeKnora 模型服务返回的数据不完整。") from None


@settings_router.post("/get")
async def get_settings(request: Request) -> JSONResponse:
    return await _proxy(request, "GET")


@settings_router.post("/test")
async def test_settings(request: Request, body: WeKnoraModelTestRequest) -> JSONResponse:
    return await _proxy(request, "POST", body.payload())


@settings_router.post("/put")
async def put_settings(request: Request, body: WeKnoraModelPutRequest) -> JSONResponse:
    return await _proxy(request, "PUT", body.payload())
