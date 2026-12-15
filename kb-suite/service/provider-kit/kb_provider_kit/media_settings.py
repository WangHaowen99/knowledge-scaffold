"""Shared media service configuration and validation for adapters."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

from .media_config import Settings, get_settings


KINDS = {"asr": "语音转写", "video": "视频理解"}
MASK = "******"
MAX_URL_CHARS = 512
MAX_MODEL_CHARS = 200
MAX_KEY_CHARS = 1024
# names the address to use instead; a message for the user, not a request
LOOPBACK_HINT = "127.0.0.1 和 localhost 在容器里指的是服务自己：同一台机器上的服务请填 http://host.docker.internal:端口"  # NOSONAR(S5332)


class SettingError(ValueError):
    pass


@dataclass(frozen=True)
class MediaService:
    kind: str
    enabled: bool
    api_url: str
    model: str
    api_key: str
    # "settings" (saved on the page) or "deployment" (KBS_ASR_*)
    source: str

    def endpoint(self, settings: Settings | None = None) -> tuple[str, str]:
        """(address, key) to call: the main model service and its key when no address was given."""

        if self.api_url or self.source == "deployment":
            return self.api_url, self.api_key
        settings = settings or get_settings()
        return settings.llm_base_url.strip().rstrip("/"), self.api_key or settings.llm_api_key

    @property
    def usable(self) -> bool:
        """Whether files go to it. KBS_ASR_ENABLED alone is enough, as it always was (a missing address is reported
        when a file is parsed); a page setting needs a model and an address (or the main model service)."""

        if self.source == "deployment":
            return self.enabled
        return self.enabled and bool(self.model) and bool(self.endpoint()[0])

    def setting(self) -> dict:
        return {"enabled": self.enabled, "api_url": self.api_url, "model": self.model, "api_key": self.api_key}


def from_deployment(kind: str, settings: Settings | None = None) -> MediaService:
    settings = settings or get_settings()
    if kind == "asr":
        return MediaService("asr", settings.asr_enabled, settings.asr_api_url.strip().rstrip("/"),
                            settings.asr_model.strip(), settings.asr_api_key, "deployment")
    return MediaService(kind, False, "", "", "", "deployment")


def from_saved(kind: str, value: dict) -> MediaService:
    return MediaService(kind, bool(value.get("enabled")), str(value.get("api_url") or ""), str(value.get("model") or ""),
                        str(value.get("api_key") or ""), "settings")


def check_url(value: object, label: str = "服务") -> str:
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if len(url) > MAX_URL_CHARS:
        raise SettingError(f"{label}地址太长")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 -- raises on a port that is not a number
    except ValueError as exc:
        raise SettingError(f"{label}地址不是合法的网址") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SettingError(f"{label}地址要以 http:// 或 https:// 开头，并带上主机名")
    if _loopback(parts.hostname):
        raise SettingError(LOOPBACK_HINT)
    if any((parts.username, parts.password, parts.query, parts.fragment)):
        raise SettingError(f"{label}地址不能带用户名、密码、查询参数或锚点")
    return url


def check_setting(kind: str, body: object) -> dict:
    label = KINDS[kind]
    if not isinstance(body, dict):
        raise SettingError(f"{label}设置必须是对象")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise SettingError("enabled 必须是 true 或 false")
    model = body.get("model") or ""
    key = body.get("api_key") or ""
    if not isinstance(model, str) or len(model.strip()) > MAX_MODEL_CHARS:
        raise SettingError("模型名必须是不超过 200 个字符的字符串")
    if not isinstance(key, str) or len(key) > MAX_KEY_CHARS:
        raise SettingError("密钥必须是不超过 1024 个字符的字符串")
    url = check_url(body.get("api_url"), label)
    if enabled and not model.strip():
        raise SettingError(f"开启{label}时要填写模型名")
    if enabled and not url and not get_settings().llm_base_url.strip():
        raise SettingError(f"{label}的服务地址留空时沿用主模型服务，请配置 KBS_LLM_BASE_URL 或填写服务地址")
    return {"enabled": enabled, "api_url": url, "model": model.strip(), "api_key": key.strip()}


async def view(service: MediaService) -> dict:
    from .media_check import reachable

    if service.enabled:
        status = await reachable(service)
    else:
        status = {"available": False, "message": "未开启"}
    return {**service.setting(), "api_key": MASK if service.api_key else "", "source": service.source, "status": status}


def _loopback(host: str) -> bool:
    """An address that, inside a container, is the container itself."""

    name = host.lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False
