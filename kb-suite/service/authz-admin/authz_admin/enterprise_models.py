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
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_CREDENTIAL = re.compile(
    r"""(?i)(?:bearer|basic|\btoken)\s+["']?[^\s,;"':=：][^\s,;"']*"""
    r"""|(?<![a-z0-9])sk-[a-z0-9_.-]+|[a-f0-9]{32,}|eyJ[\w-]+\.[\w.-]+"""
    r"""|(?<![a-z0-9_])(?:[a-z0-9]+_)*(?<!invalid_)(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|"""
    r"""token|authorization|password|secret|密钥)"""
    r"""["']?\s*(?:provided\s*)?[:=：]\s*(?:(?:bearer|basic)\s+)?(?:"[^"]*"|'[^']*'|[^\s,;}]+)"""
)
_RESOURCE = re.compile(
    r"""(?i)https?://[^\s"'<>]+|/(?:knowledge|documents|chunks)/[^\s"'<>]+"""
    r"""|(?:existing)?(?:doc(?:ument)?|knowledge|chunk|文档)[_ -]?ids?"""
    r"""["']?\s*[:=：]?\s*(?:\[[^\]]*\]|["']?[\w.-]+)|wk_[\w-]+"""
    r"|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|(?:SSRF|WEKNORA)_[A-Z0-9_]+"
)
_ADDRESS = re.compile(
    r"(?i)(?:\[?::ffff:)?(?:\d{1,3}\.){3}\d{1,3}\]?(?::\d+)?"
    r"|\[?(?:(?:[a-f0-9]{1,4}:){0,6}[a-f0-9]{0,4}::[a-f0-9:]*|(?:[a-f0-9]{1,4}:){7}[a-f0-9]{1,4})\]?(?::\d+)?"
)
_UNAVAILABLE = "WeKnora 模型服务暂时不可用。"
_TIMEOUT = "WeKnora 模型服务响应超时，请刷新后核对配置。"
_MAX_REASON = 400


def _redact(value, secrets: list[str]):
    # The adapter already masks credentials. Also guard against echoed inputs in diagnostics.
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "******")
        value = _CONTROL.sub(" ", value)
        for pattern in (_CREDENTIAL, _RESOURCE, _ADDRESS):
            value = pattern.sub("******", value)
        return value.strip()[:_MAX_REASON]
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value]
    if isinstance(value, dict):
        return {_redact(k, secrets): _redact(v, secrets) for k, v in value.items() if not _SECRET.search(k)}
    return value


def _error_response(status: int, data: object, secrets: list[str]) -> JSONResponse:
    payload = data if isinstance(data, dict) else {}
    raw = payload.get("error")
    fields = raw if isinstance(raw, dict) else {"message": raw}
    error = {}
    for name in ("message", "kind", "upstream_error", "code"):
        value = fields.get(name)
        if not isinstance(value, str):
            continue
        cleaned = _redact(value, secrets)
        if cleaned:
            error[name] = cleaned
    detail = payload.get("detail")
    message = error.get("message") or error.get("upstream_error")
    if not message and isinstance(detail, str):
        message = _redact(detail, secrets)
    invalid = status in (400, 422)
    if not invalid and not message:
        if status == 504:
            raise HTTPException(504, _TIMEOUT)
        raise HTTPException(502, _UNAVAILABLE)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", error.get("code", "")):
        error["code"] = "bad_request" if invalid else "backend_error"
    detail = message or "模型参数无效，请检查后重试。"
    error["message"] = detail
    upstream = error.get("upstream_error")
    if upstream and upstream not in detail:
        detail += " " + upstream
    if status == 504:
        detail = _TIMEOUT + detail
    elif not invalid:
        status = 502
        detail = "WeKnora 模型服务异常：" + detail
    return JSONResponse({"detail": detail[:_MAX_REASON], "error": error}, status_code=status)


async def _proxy(request: Request, method: str, body: dict | None = None) -> JSONResponse:
    runtime = request.app.state.runtime
    test = method == "POST"
    path = "/v1/settings/test" if test else "/v1/settings"
    try:
        response = await runtime.call_weknora_settings(method, path, body)
    except HTTPException as exc:
        if exc.status_code == 502:
            raise HTTPException(502, _UNAVAILABLE) from None
        raise
    secrets = [runtime.settings.weknora_adapter_key.get_secret_value().strip()]
    if body:
        entries = [body] if test else body.values()
        secrets.extend(entry["api_key"] for entry in entries)
    try:
        data = response.json()
    except (ValueError, RecursionError):
        data = None
    if response.status_code != 200:
        return _error_response(response.status_code, data, secrets)
    try:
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
