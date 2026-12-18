"""Use the signed-in user's enterprise Agent model for desktop chat completions."""

import hashlib
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from jiuwenswarm.enterprise.config.effective import load_effective_enterprise_config
from jiuwenswarm.enterprise.config.effective.loader import invalidate_enterprise_config_caches
from jiuwenswarm.enterprise.config.effective.apply_models import (
    apply_enterprise_models_to_config,
    model_entity_to_config_entry,
)


def desktop_model_id(entity: dict) -> str:
    # Gateway exposes model_name and alias, but no stable template ID in 0.2.10.
    name = str(entity.get("model_id") or "").strip()
    alias = str(entity.get("template_name") or "")
    return "mdl_desktop_" + hashlib.sha256((name + "\0" + alias).encode()).hexdigest()


async def resolve_model(context: dict, requested: str = "") -> dict:
    routing = {key: context[key] for key in ("group_id", "bot_id", "user_id")}
    request = SimpleNamespace(metadata={"routing": routing})
    try:
        # This process doesn't receive the AgentServer's management change notifications.
        invalidate_enterprise_config_caches()
        policy = await load_effective_enterprise_config(request, ["default_model"])
        if requested and requested != "enterprise-default":
            choices = policy.models.get("default_model", []) if policy else []
            matches = []
            for item in choices:
                if not item.get("enabled", True) or not item.get("model_id"):
                    continue
                if desktop_model_id(item) == requested:
                    matches.append(item)
            if len(matches) != 1:
                raise HTTPException(400, "所选模型不可用，请刷新模型列表。")
            entry = model_entity_to_config_entry(matches[0])
        else:
            config, _ = apply_enterprise_models_to_config({}, policy) if policy else ({}, False)
            entry = config.get("models", {}).get("default", {})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "企业模型配置暂时不可用") from exc
    client = entry.get("model_client_config", {})
    if not client.get("model_name") or not client.get("api_base"):
        raise HTTPException(503, "请在管理平面为当前助手分配可用的默认模型")
    if client.get("client_provider", "").lower() not in {"openai", "openai_compatible", "openai-compatible"}:
        raise HTTPException(503, "当前企业模型需要 OpenAI 兼容接口")
    return entry


async def complete(request: Request, context: dict, *, allow_selection: bool = False,
                   client: httpx.AsyncClient | None = None) -> StreamingResponse:
    try:
        data = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "模型请求格式错误") from exc
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise HTTPException(400, "缺少对话消息")
    requested = data.get("model", "") if allow_selection else ""
    if not isinstance(requested, str):
        raise HTTPException(400, "模型参数无效")
    entry = await resolve_model(context, requested)
    model = entry["model_client_config"]
    base = model["api_base"].rstrip("/")
    if urlsplit(base).scheme not in {"http", "https"}:
        raise HTTPException(503, "企业模型服务地址无效")
    # Only the management plane selects the endpoint, headers and model.
    fields = ("messages", "stream", "stream_options", "tools", "tool_choice", "parallel_tool_calls",
              "response_format", "stop", "max_tokens", "max_completion_tokens", "temperature",
              "top_p", "frequency_penalty", "presence_penalty", "reasoning_effort")
    payload = {name: data[name] for name in fields if name in data}
    params = entry.get("model_config_obj") or {}
    for name in ("temperature", "top_p", "max_tokens", "frequency_penalty", "presence_penalty"):
        if params.get(name) is not None:
            payload[name] = params[name]
    payload["model"] = model["model_name"]
    headers = httpx.Headers(model.get("custom_headers") or {})
    if model.get("api_key"):
        headers["Authorization"] = "Bearer " + model["api_key"]
    if client is None:
        client = request.app.state.http
    req = client.build_request("POST", urljoin(f"{base}/", "chat/completions"), headers=headers, json=payload,
                               timeout=httpx.Timeout(float(model.get("timeout") or 180), connect=10))
    try:
        response = await client.send(req, stream=True)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "企业模型服务连接失败") from exc
    if not response.is_success:
        await response.aclose()
        status = response.status_code if response.status_code in {400, 413, 429, 503} else 502
        raise HTTPException(status, f"企业模型服务请求失败（HTTP {response.status_code}）")

    async def chunks():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()

    return StreamingResponse(chunks(), headers={
        "Content-Type": response.headers.get("content-type", "application/json"),
        "Cache-Control": "no-store",
    })
