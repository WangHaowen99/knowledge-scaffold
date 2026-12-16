"""Report Auth role compatibility without changing accounts or granting privileges."""

import json
import urllib.request

from .. import config
from ..services import auth


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(request):
    # Never forward the Auth administration credential to a redirect target.
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=3)


def probe_ops():
    if not auth.ENABLED:
        return "ok", "本地模式，未启用远程认证"
    try:
        with _open(f"{auth.AUTH_URL}/capabilities") as response:
            capabilities = json.loads(response.read(16385))
        roles = capabilities.get("roles_supported") if isinstance(capabilities, dict) else None
        if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
            return "warn", "无法确认 Auth 的运维角色能力，请升级或核对独立 Auth 发布包"
        if "ops" not in roles:
            return "warn", "Auth 不支持 ops 角色，请由 Auth 维护方升级配套发布包"
    except (OSError, ValueError):
        return "warn", "无法读取 Auth 角色能力，请检查独立 Auth 版本和连接"
    if not config.AUTH_ADMIN_TOKEN:
        return "warn", "Auth 支持 ops，但未配置管理接口凭据，无法确认运维账号；请配置后通过用户管理授权"
    # Counts are only reported as readiness; account details never enter health output.
    request = urllib.request.Request(f"{auth.AUTH_URL}/admin/users",
                                     headers={"X-Admin-Token": config.AUTH_ADMIN_TOKEN})
    try:
        with _open(request) as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return "warn", "账号目录超过探测上限，请通过用户管理确认 ops 账号"
        payload = json.loads(raw)
        users = payload.get("users") if isinstance(payload, dict) else None
        if not isinstance(users, list) or not all(isinstance(user, dict) for user in users):
            return "warn", "账号目录响应无效，无法确认 ops 账号"
        if not any(user.get("role") == "ops" and not user.get("disabled", False) for user in users):
            return "warn", "当前没有可用 ops 账号，请管理员在「用户与审计」为独立账号授予运维角色；保留至少一位管理员"
    except (OSError, ValueError):
        return "warn", "Auth 支持 ops，但管理接口不可用，请检查管理凭据后授权运维账号"
    return "ok", None
