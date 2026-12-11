"""Model settings and disposable connectivity probes through WeKnora's model API."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from urllib.parse import urlsplit

from kb_provider_kit import ProviderError, segment

from .client import WeKnora, get_settings
from .mapping import scrub_network

MASK = "******"
MODEL_TYPES = {"chat": "KnowledgeQA", "embedding": "Embedding"}
PROVIDERS = ["generic", "volcengine", "dashscope", "openai", "deepseek", "zhipu", "aliyun",
             "siliconflow", "openrouter", "google"]
PROBE_NAME = "connectivity-probe"
_FIELDS = {
    "model_id": {"type": "string", "description": "要更新的远程模型 ID；留空时使用默认模型"},
    "name": {"type": "string", "minLength": 1, "maxLength": 200, "title": "模型名"},
    "base_url": {"type": "string", "minLength": 1, "maxLength": 512, "title": "模型地址"},
    "provider": {"type": "string", "minLength": 1, "maxLength": 64, "default": "generic"},
    "api_key": {"type": "string", "maxLength": 1024, "x-secret": True, "title": "API Key"},
}
SETTINGS_SCHEMA = {
    "type": "object",
    "properties": {
        "chat": {"type": "object", "title": "对话模型", "properties": copy.deepcopy(_FIELDS),
                 "required": ["name", "base_url", "api_key"],
                 "description": "保存前校验连通性，无需重启；使用该模型的后续请求立即生效。"},
        "embedding": {
            "type": "object", "title": "向量模型",
            "properties": {**copy.deepcopy(_FIELDS),
                           "dimension": {"type": "integer", "minimum": 1, "maximum": 65536, "default": 1024}},
            "required": ["name", "base_url", "api_key", "dimension"],
            "description": "保存前校验连通性；改变模型或维度后需另行重建已有文档索引，不自动重建。",
        },
    },
}
_SECRET_FIELD = re.compile(
    r"(?i)([\"']?(?:api[_-]?key|access[_-]?token|token|password|secret|authorization)[\"']?\s*[:=]\s*)"
    r"(?:[\"'][^\"']*[\"']|[^\s,;}]+)"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[^\s,;\"']+")
_SECRET_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]+|[a-fA-F0-9]{32,})\b")


class ModelSettingsError(ProviderError):
    def __init__(self, status: int, code: str, message: str, details: dict) -> None:
        super().__init__(status, code, message)
        self.details = details


def sanitize_model_error(raw: object, api_key: str = "") -> str:
    text = str(raw or "模型连通性验证失败")
    if api_key and api_key != MASK:
        text = text.replace(api_key, MASK)
    text = _BEARER.sub("Bearer " + MASK, text)
    text = _SECRET_FIELD.sub(lambda match: match[1] + MASK, text)
    return scrub_network(_SECRET_TOKEN.sub(MASK, text))


def _safe_value(value: object, api_key: str) -> object:
    if isinstance(value, str):
        return sanitize_model_error(value, api_key)
    if isinstance(value, list):
        return [_safe_value(item, api_key) for item in value]
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            if not re.search(r"(?i)key|token|secret|password|authorization", key):
                safe[sanitize_model_error(key, api_key)] = _safe_value(item, api_key)
        return safe
    return value


def _text(payload: dict, field: str, limit: int, default: str = "") -> str:
    value = payload.get(field, default)
    if not isinstance(value, str) or len(value) > limit:
        raise ProviderError(400, "bad_request", f"{field} 必须是长度不超过 {limit} 的字符串")
    return value.strip()


def _base_url(value: str) -> str:
    try:
        url = urlsplit(value)
        valid = url.scheme in ("http", "https") and bool(url.hostname) and url.port != 0
        forbidden = url.username is not None or url.password is not None or "?" in value or "#" in value
    except ValueError as exc:
        raise ProviderError(400, "bad_request", "base_url 格式无效") from exc
    if not valid or forbidden or re.search(r"[\s\\]", value):
        raise ProviderError(400, "bad_request", "base_url 必须是无认证信息、查询参数和锚点的 HTTP(S) 地址")
    return value.rstrip("/")


def validate(kind: str, payload: object) -> dict:
    if not isinstance(kind, str) or kind not in MODEL_TYPES:
        raise ProviderError(400, "bad_request", "kind 必须是 chat 或 embedding")
    if not isinstance(payload, dict):
        raise ProviderError(400, "bad_request", "模型设置必须是对象")
    name = _text(payload, "name", 200, "")
    base_url = _text(payload, "base_url", 512, "")
    provider = _text(payload, "provider", 64, "generic")
    _text(payload, "api_key", 1024, "")
    model_id = _text(payload, "model_id", 200, "")
    if not name or not provider:
        raise ProviderError(400, "bad_request", "name 和 provider 不能为空")
    values = {
        "name": name,
        "base_url": _base_url(base_url),
        "provider": provider,
        # Keep credentials verbatim: whitespace can be significant to a provider.
        "api_key": payload.get("api_key", ""),
        "model_id": model_id,
    }
    if kind == "embedding":
        dimension = payload.get("dimension")
        if type(dimension) is not int or not 1 <= dimension <= 65536:
            raise ProviderError(400, "bad_request", "dimension 必须是 1 到 65536 的整数")
        values["dimension"] = dimension
    return values


def _state(client: WeKnora) -> dict:
    state = getattr(client, "model_settings_state", None)
    if state is None:
        state = {"lock": asyncio.Lock(), "ids": {}}
        client.model_settings_state = state
    return state


def _matches(model: dict, kind: str) -> bool:
    return (model.get("type") == MODEL_TYPES[kind] and model.get("source") == "remote"
            and not model.get("is_builtin") and model.get("display_name") != PROBE_NAME)


async def _resolve(client: WeKnora, kind: str, model_id: str = "") -> dict | None:
    settings = get_settings()
    configured = settings.chat_model_id if kind == "chat" else settings.embedding_model_id
    target = model_id or _state(client)["ids"].get(kind) or configured
    if target:
        try:
            model = await client.data("GET", f"/models/{segment(target)}")
        except ProviderError as exc:
            if exc.status != 404 or model_id:
                raise
        else:
            if model and _matches(model, kind):
                return model
            raise ProviderError(400, "bad_request", "目标模型必须是对应类型的远程模型")
    models = await client.data("GET", "/models") or []
    candidates = [model for model in models if _matches(model, kind) and model.get("status") == "active"]
    if not candidates:
        return None
    return await client.data("GET", f"/models/{segment(candidates[0]['id'])}")


def _view(model: dict | None, kind: str) -> dict:
    model = model or {}
    params = model.get("parameters") or {}
    configured_key = ((model.get("credentials") or {}).get("api_key") or {}).get("configured", False)
    view = {"model_id": str(model.get("id") or ""), "name": model.get("name") or "",
            "base_url": params.get("base_url") or "", "provider": params.get("provider") or "generic",
            "api_key": MASK if configured_key else "", "configured": bool(model)}
    if kind == "embedding":
        view["dimension"] = int((params.get("embedding_parameters") or {}).get("dimension") or 0)
    return view


async def get_settings_view(client: WeKnora) -> dict:
    return {**{kind: _view(await _resolve(client, kind), kind) for kind in MODEL_TYPES}, "providers": PROVIDERS}


def _model_body(kind: str, values: dict, current: dict | None = None, *, create: bool = False) -> dict:
    params = copy.deepcopy((current or {}).get("parameters") or {})
    params.update({"base_url": values["base_url"], "provider": values["provider"]})
    params.pop("api_key", None)
    if kind == "embedding":
        params["embedding_parameters"] = {**params.get("embedding_parameters", {}), "dimension": values["dimension"]}
    if create:
        params["api_key"] = values["api_key"]
    return {"name": values["name"], "type": MODEL_TYPES[kind], "source": "remote", "parameters": params}


def _unchanged(kind: str, values: dict, current: dict) -> bool:
    view = _view(current, kind)
    fields = ["name", "base_url", "provider"] + (["dimension"] if kind == "embedding" else [])
    return all(values.get(field) == view.get(field) for field in fields)


async def _debug(client: WeKnora, model_id: str, kind: str) -> dict:
    data = {"input": "connectivity check"}
    if kind == "chat":
        data = {"input": "Reply with OK.", "options": json.dumps({"max_tokens": 16})}
    return await client.data("POST", f"/models/{segment(model_id)}/debug", data=data)


async def _probe(client: WeKnora, kind: str, values: dict, current: dict | None) -> dict:
    keep = values["api_key"] == MASK
    if keep and _unchanged(kind, values, current):
        return await _debug(client, current["id"], kind)
    temporary_id = None
    try:
        if keep:
            temporary = await client.data("POST", f"/models/{segment(current['id'])}/copy",
                                          json={"display_name": PROBE_NAME})
        else:
            body = _model_body(kind, values, current, create=True)
            temporary = await client.data("POST", "/models", json={**body, "display_name": PROBE_NAME})
        temporary_id = temporary["id"]
        if keep:
            await client.data("PUT", f"/models/{segment(temporary_id)}", json=_model_body(kind, values, current))
        return await _debug(client, temporary_id, kind)
    finally:
        if temporary_id:
            # A failed cleanup must fail the probe, so a save cannot silently leave a temporary model behind.
            await client.call("DELETE", f"/models/{segment(temporary_id)}")


async def test_model(client: WeKnora, kind: str, payload: object) -> dict:
    values = validate(kind, payload)
    async with _state(client)["lock"]:
        return await _test(client, kind, values)


async def _test(client: WeKnora, kind: str, values: dict) -> dict:
    started = time.monotonic()
    result = {"ok": False, "kind": kind, "error": None, "dimension": None, "observations": {}}
    try:
        current = await _resolve(client, kind, values["model_id"])
        if values["api_key"] == MASK and not _view(current, kind)["api_key"]:
            raise ModelSettingsError(400, "bad_request", "当前没有已保存的模型密钥，请填写新的 API Key", {})
        data = await _probe(client, kind, values, current)
        result["ok"] = data.get("ok") is True
        result["observations"] = _safe_value(data.get("observations") or {}, values["api_key"])
        if result["ok"]:
            result["dimension"] = result["observations"].get("dimension") if kind == "embedding" else None
        else:
            result["error"] = sanitize_model_error(data.get("error"), values["api_key"])
    except ModelSettingsError:
        raise
    except ProviderError as exc:
        status = getattr(exc, "upstream_status", exc.status)
        result["error"] = sanitize_model_error(f"{status} {exc.code}: {exc.message}", values["api_key"])
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return result


async def _save(client: WeKnora, kind: str, values: dict) -> None:
    current = await _resolve(client, kind, values["model_id"])
    if current:
        path = f"/models/{segment(current['id'])}"
        await client.data("PUT", path, json=_model_body(kind, values, current))
        if values["api_key"] == "":
            await client.call("DELETE", f"{path}/credentials/api_key")
        elif values["api_key"] != MASK:
            await client.data("PUT", f"{path}/credentials", json={"api_key": values["api_key"]})
        _state(client)["ids"][kind] = current["id"]
    else:
        if values["api_key"] == MASK:
            raise ProviderError(400, "bad_request", "当前没有已保存的模型密钥，请填写新的 API Key")
        model = await client.data("POST", "/models", json=_model_body(kind, values, create=True))
        _state(client)["ids"][kind] = model["id"]


async def update_settings(client: WeKnora, body: object) -> dict:
    if not isinstance(body, dict) or not body or set(body) - MODEL_TYPES.keys():
        raise ProviderError(400, "bad_request", "设置必须包含 chat 和/或 embedding")
    values = {kind: validate(kind, payload) for kind, payload in body.items()}
    async with _state(client)["lock"]:
        results = {}
        for kind, payload in values.items():
            result = await _test(client, kind, payload)
            if not result["ok"]:
                label = "对话模型" if kind == "chat" else "向量模型"
                raise ModelSettingsError(400, "model_test_failed", f"{label}连通性验证失败：{result['error']}",
                                         {"kind": kind, "upstream_error": result["error"]})
            results[kind] = result
        try:
            for kind, payload in values.items():
                await _save(client, kind, payload)
            return {**await get_settings_view(client), "test_results": results}
        except ProviderError as exc:
            message = f"{getattr(exc, 'upstream_status', exc.status)} {exc.code}: {exc.message}"
            for payload in values.values():
                message = sanitize_model_error(message, payload["api_key"])
            raise ProviderError(exc.status, exc.code, message) from exc
