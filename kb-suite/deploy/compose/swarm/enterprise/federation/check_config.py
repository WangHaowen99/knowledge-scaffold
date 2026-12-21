"""Offline preflight for the single employee connection. Never print configuration values."""
import argparse
import json
import logging
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

LOCAL = {"localhost", "127.0.0.1", "::1"}


def origin(value, *, workbench=False):
    try:
        url = urlsplit(value)
        _ = url.port
    except ValueError:
        return None
    if not url.hostname or url.username is not None or url.password is not None:
        return None
    if any(char.isspace() or char in "\\?#" for char in value):
        return None
    if url.scheme not in ("http", "https"):
        return None
    if url.scheme == "http" and not workbench and url.hostname not in LOCAL:
        return None
    return f"{url.scheme}://{url.netloc}"


def issues(config, work_origin):
    """Catch common deployment mistakes before creating a session or restarting services."""
    entries = config.get("connections") if isinstance(config, dict) else None
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        return ["connections 需包含一个员工连接"]
    entry = entries[0]
    errors = []
    required = ("connection_id", "name", "organization_id", "client_id", "client_secret",
                "issuer", "authorization_endpoint", "token_endpoint", "userinfo_endpoint",
                "scope", "redirect_uri", "subject_field")
    for key in required:
        value = entry.get(key)
        missing = not isinstance(value, str) or not value.strip()
        if missing or value.startswith("<") or "${" in value:
            errors.append(f"请填写 {key}，配置不会展开环境变量")
    if errors:
        return errors
    if entry.get("provider_type") != "oauth2_userinfo" or entry.get("user_id_strategy") != "external_subject":
        errors.append("使用企业员工编号作为平台用户 ID 需要 oauth2_userinfo 和 external_subject")
    prefix = entry.get("subject_prefix")
    if prefix is not None and (not isinstance(prefix, str) or not re.fullmatch(r"\S+", prefix)):
        errors.append("subject_prefix 需为不含空白的非空字符串，无前缀时请省略此项")
    for key in ("connection_id", "organization_id"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", entry[key]):
            errors.append(f"{key} 需为 1 到 64 位字母、数字、下划线或连字符")
    if entry["organization_id"] == "__none__":
        errors.append("organization_id 不能是无组织占位值")
    if entry.get("userinfo_auth", "bearer") not in ("bearer", "query"):
        errors.append("userinfo_auth 需为 bearer 或 query")
    for key in ("handoff_access_token", "pkce"):
        if key in entry and not isinstance(entry[key], bool):
            errors.append(f"{key} 请使用 JSON 布尔值")
    if "tenant_field" in entry or "expected_tenant" in entry:
        pair = (entry.get("tenant_field"), entry.get("expected_tenant"))
        if not all(isinstance(value, str) and value.strip() for value in pair):
            errors.append("tenant_field 和 expected_tenant 需配对填写")
    issuer = origin(entry["issuer"])
    if not issuer or urlsplit(issuer).hostname == "login.example.org":
        errors.append("请填写实际 issuer，使用 HTTPS 或本机回环地址")
    elif urlsplit(issuer).hostname not in LOCAL and entry.get("expected_tenant") == "sample-tenant":
        errors.append("请确认并替换示例租户 expected_tenant")
    for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "logout_endpoint"):
        if key == "logout_endpoint" and entry.get(key) is None:
            continue
        if not isinstance(entry[key], str) or origin(entry[key]) != issuer:
            errors.append(f"请检查 {key} 的 URL，并确保与 issuer 同源")
    web = work_origin.removesuffix("/")
    if origin(web, workbench=True) != web or urlsplit(web).hostname == "work.example.org":
        errors.append("请提供工作台的 HTTP 或 HTTPS 地址，包含主机和所需端口，不含路径")
    if entry["redirect_uri"] != f"{web}/idp/v1/auth/federation/{entry['connection_id']}/callback":
        errors.append("redirect_uri 与工作台地址或连接标识不匹配")
    return errors


def subject_mapping(entry):
    """Describe the mapping without printing user-supplied configuration values."""
    if entry.get("subject_prefix") == "uuid~" and entry["subject_field"] == "uuid":
        return "平台 ID 取 uuid 去掉开头 uuid~ 后的字符串。"
    if entry.get("subject_prefix"):
        return "平台 ID 取指定字段去掉配置前缀后的字符串。"
    if entry["subject_field"] == "globalUserID":
        return ('当前配置仍使用 globalUserID。若要使用新版默认规则，'
                '请设置 subject_field="uuid" 和 subject_prefix="uuid~"。')
    return "平台 ID 直接使用指定字段的原值。"


def handoff_status(entry):
    if not entry.get("handoff_access_token", False):
        return "员工令牌交接已关闭（默认）。如需开启，请设置 handoff_access_token=true。"
    return ("员工令牌交接已开启。工作台浏览器将保存企业访问令牌。"
            "请核对预置 MCP 连接器的受信任地址和 forward_user_token 配置。"
            "如需关闭，请设置 handoff_access_token=false。")


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--work-origin", required=True, help="浏览器访问工作台的 HTTP 或 HTTPS 地址")
    args = parser.parse_args()
    try:
        data = json.loads(args.file.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    except (OSError, ValueError, RecursionError):
        parser.exit(2, "无法读取配置，请检查权限、UTF-8、JSON 格式及重复字段。\n")
    errors = issues(data, args.work_origin)
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    entry = data["connections"][0]
    output = logging.Logger("enterprise.federation.check", level=logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info("员工连接基础检查通过。未访问认证服务，完整字段校验由 Identity 执行。")
    output.info(subject_mapping(entry))
    web = urlsplit(args.work_origin)
    if web.scheme == "http" and web.hostname not in LOCAL:
        output.warning("工作台使用 HTTP，登录码和令牌将以明文传输。生产环境建议使用 HTTPS。")
    output.info(handoff_status(entry))
    if not entry.get("logout_endpoint"):
        output.info("未配置企业注销，退出后可能由原账号自动登录。")
    if not entry.get("tenant_field"):
        output.info("未校验企业租户，请确认身份源仅服务单一可信租户。")
    if entry["organization_id"] == "org_a":
        output.info("组织仍为示例值，请在 Manager 核对目标组织 ID。")


if __name__ == "__main__":
    main()
