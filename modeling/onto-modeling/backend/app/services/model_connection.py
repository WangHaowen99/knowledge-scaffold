"""Bounded, read-only model probes; never persist drafts or expose upstream errors."""

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .. import config
from . import model_settings

MAX_RESPONSE_BYTES = 65536
PROBE_OUTPUT_TOKENS = 256


class _UnsupportedSource(Exception):
    """A direct HTTP probe cannot reproduce this CLI configuration."""


class _OutputBudgetExceeded(Exception):
    """The upstream accepted the request but could not finish generation."""


def _check_claude_settings_source() -> None:
    directory = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        settings = json.loads((directory / "settings.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        raise _UnsupportedSource from None
    if not isinstance(settings, dict):
        raise _UnsupportedSource
    env = settings.get("env", {})
    if not isinstance(env, dict):
        raise _UnsupportedSource
    # CLI user settings can override process/admin env. Do not claim parity by
    # partially reimplementing CLI config precedence or executing apiKeyHelper.
    if settings.get("model") or settings.get("apiKeyHelper"):
        raise _UnsupportedSource
    if any(name.startswith("ANTHROPIC_") for name in env):
        raise _UnsupportedSource


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward a saved credential to a redirect target.


def resolve(engine: str, draft: dict) -> dict:
    if engine not in ("claude", "jiuwen"):
        raise model_settings.ModelConfigError("未知引擎")
    saved = model_settings.load()
    if engine == "claude":
        _check_claude_settings_source()
        deployed = {
            "base_url": os.environ.get("ANTHROPIC_BASE_URL", ""),
            "model": os.environ.get("ANTHROPIC_MODEL", ""),
            "api_key": os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY", ""),
        }
    else:
        saved = saved.get("jiuwen") or {}
        deployed = {"base_url": config.JIUWEN_BASE_URL, "model": config.JIUWEN_MODEL,
                    "api_key": config.JIUWEN_API_KEY}
    result = {}
    for field in ("base_url", "model", "api_key"):
        value = draft.get(field)
        # Empty credentials mean reuse; empty URL/model mean deployment fallback.
        if value is None or (field == "api_key" and not value.strip()):
            value = saved.get(field)
        result[field] = (value or deployed[field] or "").strip()
    result["bearer"] = engine != "claude" or bool(
        (draft.get("api_key") or "").strip() or saved.get("api_key") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    )
    return result


def _request(engine: str, values: dict) -> urllib.request.Request:
    base = values["base_url"].rstrip("/")
    parsed = urlsplit(base)
    invalid_authority = not parsed.hostname or parsed.username or parsed.password
    invalid_suffix = parsed.query or parsed.fragment
    if parsed.scheme not in ("http", "https") or invalid_authority or invalid_suffix:
        raise model_settings.ModelConfigError("请填写有效的 HTTP(S) 网关地址")
    if not values["model"] or not values["api_key"]:
        raise model_settings.ModelConfigError("测试需要明确的模型和密钥；可填写表单或使用已保存的部署配置")
    headers = {"Content-Type": "application/json"}
    key = values["api_key"]
    headers["Authorization" if values["bearer"] else "x-api-key"] = f"Bearer {key}" if values["bearer"] else key
    body = {"model": values["model"], "stream": False}
    if engine == "claude":
        suffix = "messages"
        headers["anthropic-version"] = "2023-06-01"
        body.update(max_tokens=PROBE_OUTPUT_TOKENS, messages=[{"role": "user", "content": "Reply OK."}])
        # Match Claude CLI: /v1 is appended even if it already appears in base.
        base += "/v1"
    elif config.JIUWEN_API_MODE == "responses":
        suffix = "responses"
        body.update(max_output_tokens=PROBE_OUTPUT_TOKENS, input="Reply OK.")
    elif config.JIUWEN_API_MODE == "chat_completions":
        suffix = "chat/completions"
        body.update(max_tokens=PROBE_OUTPUT_TOKENS, messages=[{"role": "user", "content": "Reply OK."}])
    else:
        raise model_settings.ModelConfigError("当前模型协议不支持连接测试")
    return urllib.request.Request(base + "/" + suffix, data=json.dumps(body).encode(), headers=headers, method="POST")


def _error_category(code: int) -> tuple[str, str]:
    if code in (401, 403):
        return "authentication", "鉴权失败，请检查密钥及访问权限"
    if code in (400, 404, 422):
        return "model_or_protocol", "模型或接口不接受测试请求，请核对模型、网关路径及协议"
    if code == 429:
        return "rate_limit", "模型服务限流或额度不足"
    return "upstream", "模型服务返回异常，请检查网关状态（不跟随重定向）"


def _has_answer(engine: str, data: dict) -> bool:
    def text_blocks(blocks):
        return isinstance(blocks, list) and any(
            isinstance(block, dict) and isinstance(block.get("text"), str) and block["text"].strip()
            for block in blocks
        )

    if engine == "claude":
        return text_blocks(data.get("content"))
    if config.JIUWEN_API_MODE == "responses":
        output = data.get("output")
        return data.get("status") == "completed" and isinstance(output, list) and any(
            isinstance(item, dict) and text_blocks(item.get("content")) for item in output
        )
    choices = data.get("choices")
    return isinstance(choices, list) and any(
        isinstance(choice, dict) and isinstance(choice.get("message"), dict)
        and isinstance(choice["message"].get("content"), str) and choice["message"]["content"].strip()
        for choice in choices
    )


def _budget_exhausted(engine: str, data: dict) -> bool:
    if engine == "claude":
        return data.get("stop_reason") == "max_tokens"
    if config.JIUWEN_API_MODE == "responses":
        details = data.get("incomplete_details")
        return (data.get("status") == "incomplete" and isinstance(details, dict)
                and details.get("reason") == "max_output_tokens")
    choices = data.get("choices")
    return isinstance(choices, list) and any(
        isinstance(choice, dict) and choice.get("finish_reason") == "length"
        for choice in choices
    )


def probe(engine: str, draft: dict) -> dict:
    started = time.monotonic()
    category, message, ok = "ok", "模型连接测试通过（本次未保存配置）", False
    try:
        request = _request(engine, resolve(engine, draft))
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=10) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("response too large")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("error"):
            raise ValueError("invalid response")
        if _budget_exhausted(engine, data):
            raise _OutputBudgetExceeded
        if not _has_answer(engine, data):
            raise ValueError("missing generation")
        ok = True
    except _UnsupportedSource:
        category = "unsupported_configuration"
        message = "暂不支持测试 Claude 用户配置文件中的模型或鉴权设置；此结果不代表实际引擎不可用"
    except _OutputBudgetExceeded:
        category = "output_budget"
        message = "网关已响应，但连接测试的输出预算不足，尚未确认完整生成能力"
    except model_settings.ModelConfigError as exc:
        category, message = "configuration", str(exc)
    except urllib.error.HTTPError as exc:
        category, message = _error_category(exc.code)
        exc.close()
    except http.client.HTTPException:
        category, message = "protocol", "模型响应中断或 HTTP 协议异常，请检查网关后重试"
    except (OSError, TimeoutError):
        category, message = "network", "连接失败或超时，请检查网关地址和网络"
    except (ValueError, TypeError):
        category, message = "protocol", "模型返回格式异常，请核对网关协议"
    return {"ok": ok, "category": category, "message": message,
            "latency_ms": int((time.monotonic() - started) * 1000)}
