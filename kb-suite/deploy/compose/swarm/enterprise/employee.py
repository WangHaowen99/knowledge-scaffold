"""Single employee OAuth entry point for the built-in enterprise deployment."""

import getpass
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

from federation import check_config, demo_idp
from first_install import private_write

MODE = "KBS_AUTH_MODE"
AUTHZ_MODE = "KBS_KNOWLEDGE_AUTHZ"
DEMO_SERVICE = "employee-idp"
DEFAULT_PORT = 15198
CALLBACK = "/idp/v1/auth/federation/"


def auth_mode():
    value = os.getenv(MODE, "local")
    if value not in ("local", "oauth2", "oauth2-demo"):
        raise ValueError("KBS_AUTH_MODE / --auth 只能是 local、oauth2 或 oauth2-demo")
    return value


def uses_oauth2():
    return auth_mode() in ("oauth2", "oauth2-demo")


def external_oauth2():
    return auth_mode() == "oauth2"


def demonstration():
    return auth_mode() == "oauth2-demo"


def local_user_enabled():
    return auth_mode() in ("local", "oauth2-demo")


def federation_only_default(*, internal=True):
    return external_oauth2() if internal else False


def federation_only_enabled(*, internal=True):
    default = "true" if federation_only_default(internal=internal) else "false"
    value = os.getenv("IDENTITY_FEDERATION_ONLY", default).lower()
    if value not in ("true", "false"):
        raise ValueError("IDENTITY_FEDERATION_ONLY expects true or false")
    return value == "true"


def authz_enabled():
    value = os.getenv(AUTHZ_MODE, "on")
    if value not in ("off", "on"):
        raise ValueError("KBS_KNOWLEDGE_AUTHZ 只能是 off 或 on；使用 --authz / --no-authz")
    return value == "on"


BACKENDS = "KBS_KNOWLEDGE_BACKENDS"
BUILTIN_BACKENDS = ("dap", "weknora")


def knowledge_backends():
    """Enabled authorization knowledge backends; new built-in installs default to all built-in backends."""
    raw = os.getenv(BACKENDS, "")
    if not raw.strip():
        return BUILTIN_BACKENDS
    names = tuple(name.strip() for name in raw.split(","))
    if (not names or any(name not in BUILTIN_BACKENDS for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("KBS_KNOWLEDGE_BACKENDS 只能是 dap、weknora 或 dap,weknora")
    return tuple(name for name in BUILTIN_BACKENDS if name in names)


def _wizard_log(*, newline=True):
    logger = logging.Logger("enterprise.employee.wizard", level=logging.INFO)
    handler = logging.StreamHandler()
    if not newline:
        handler.terminator = ""
    logger.addHandler(handler)
    return logger


def _ask(label, default="", *, check=None, hint="请填写此项"):
    suffix = f" [{default}]" if default else ""
    prompt = _wizard_log(newline=False)
    notice = _wizard_log()
    while True:
        prompt.info("%s%s：", label, suffix)
        value = input().strip() or default
        if check is None or check(value):
            return value
        notice.info("%s", hint)


def _provider(value):
    return check_config.origin(value) and urlsplit(value).hostname not in check_config.LOCAL | {"login.example.org"}


def _wizard(settings):
    notice = _wizard_log()
    notice.info("企业 OAuth 2.0 登录。只在本机保存配置，应用密钥输入时不回显。")
    default_web = os.getenv("WORK_ORIGIN") or f"http://127.0.0.1:{os.getenv('KBS_USER_PORT', '15199')}"
    web = _ask("浏览器访问的工作台地址", default_web,
               check=lambda v: check_config.origin(v, workbench=True) == v.rstrip("/") and
               urlsplit(v).hostname != "work.example.org",
               hint="请输入 HTTP 或 HTTPS 地址，包含主机和所需端口，不含路径。").rstrip("/")
    callback = f"{web}{CALLBACK}staff/callback"
    notice.info("请在企业认证应用登记回调地址 %s", callback)
    issuer = _ask("企业认证基础地址（含路径，如 /saaslogin1/oauth2）", check=_provider,
                  hint="请使用 Identity 容器可访问的企业 HTTPS 地址，不能使用本机回环地址。").rstrip("/")
    notice.info("自动拼接 /authorize、/accesstoken、/userinfo。员工 ID 取 uuid 去掉开头 uuid~ 后的字符串。")
    client_id = _ask("应用标识 client_id", check=bool)
    secret = ""
    while not secret:
        secret = getpass.getpass("应用密钥 client_secret：").strip()
    group = _ask("员工所属组织 ID", "workswarm",
                 check=lambda v: v != "__none__" and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", v),
                 hint="组织 ID 需为 1 至 64 位字母、数字、下划线或连字符。")
    tenant = _ask("企业租户 ID（仅单租户身份源可留空）")
    logout = _ask("企业注销地址（可留空）",
                  check=lambda v: not v or check_config.origin(v) == check_config.origin(issuer),
                  hint="企业注销地址需与认证基础地址同源。")
    entry = dict(provider_type="oauth2_userinfo", connection_id="staff", name="员工统一认证",
                 issuer=issuer, organization_id=group, client_id=client_id, client_secret=secret,
                 redirect_uri=callback, authorization_endpoint=f"{issuer}/authorize",
                 token_endpoint=f"{issuer}/accesstoken", userinfo_endpoint=f"{issuer}/userinfo",
                 scope="base.profile", display="page", userinfo_auth="query", pkce=False,
                 handoff_access_token=False, subject_field="uuid", subject_prefix="uuid~",
                 user_id_strategy="external_subject",
                 name_fields=["displayName", "cn", "givenName", "uid"])
    if tenant:
        entry.update(tenant_field="tenantId", expected_tenant=tenant)
    if logout:
        entry["logout_endpoint"] = logout
    config = {"connections": [entry]}
    _validate(config)
    settings.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = settings / "federation"
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_write(target / "connections.json", json.dumps(config, indent=2, ensure_ascii=False) + "\n")


def _saved_mode(settings, key, filename, default, existing, aliases=None):
    marker = settings / "enterprise" / filename
    saved = marker.read_text(encoding="utf-8").strip() if marker.is_file() else None
    saved = (aliases or {}).get(saved, saved)
    allowed = ("local", "oauth2", "oauth2-demo") if key == MODE else ("off", "on")
    if saved is not None and saved not in allowed:
        raise ValueError(f"{key} 锁文件无效，请恢复原始 {filename}")
    bound = saved or (default if existing else None)
    requested = os.getenv(key)
    if bound is not None and requested is not None and requested != bound:
        coexisting = key == MODE and ({bound, requested} == {"local", "oauth2-demo"}
                                      or (bound, requested) == ("oauth2-demo", "oauth2"))
        if not coexisting:
            raise ValueError(f"{key} 已绑定为 {bound}。请使用独立的 KBS_SECRETS_DIR、项目名、端口和数据卷新装。")
    return requested if requested is not None else bound or default


def configure(settings, action, log):
    """Resolve independent installation modes before touching runtime services."""
    if "KBS_LOGIN_MODE" in os.environ:
        raise ValueError("KBS_LOGIN_MODE 已停用，请改用 --auth 或 KBS_AUTH_MODE：local、oauth2、oauth2-demo")
    base = settings / "enterprise"
    markers = ("prepared", "projects.json", "releases/history.json", "weknora.ready", "authz.ready")
    existing = any((base / name).exists() for name in markers)
    if action == "configure-login" and MODE not in os.environ:
        saved = base / "login-mode"
        os.environ[MODE] = "oauth2-demo" if saved.is_file() and saved.read_text().strip() == "oauth2-demo" else "oauth2"
    saved_login = (base / "login-mode").read_text(encoding="utf-8").strip() if (base / "login-mode").is_file() else None
    choice = _saved_mode(settings, MODE, "login-mode", "local", existing)
    knowledge_default = "on" if not existing or (base / "authz.ready").exists() else "off"
    knowledge = _saved_mode(settings, AUTHZ_MODE, "knowledge-mode", knowledge_default, existing,
                            {"legacy": "off", "authz": "on"})
    os.environ[MODE], os.environ[AUTHZ_MODE] = choice, knowledge
    auth_mode()
    authz_enabled()
    saved_backends = None
    marker = base / "backends-mode"
    if marker.is_file():
        saved_backends = marker.read_text(encoding="utf-8").strip()
        if not saved_backends or any(name not in BUILTIN_BACKENDS for name in saved_backends.split(",")):
            raise ValueError("KBS_KNOWLEDGE_BACKENDS 锁文件无效，请恢复原始 backends-mode")
    backends = None
    if knowledge == "on":
        if existing and saved_backends is None:
            saved_backends = ",".join(("dap",))  # older built-in installations only ran DA
        requested = knowledge_backends()
        if saved_backends is not None and os.getenv(BACKENDS, "").strip() and \
                tuple(saved_backends.split(",")) != requested:
            raise ValueError(f"KBS_KNOWLEDGE_BACKENDS 已绑定为 {saved_backends}。"
                             "切换后端请使用独立的 KBS_SECRETS_DIR、项目名、端口和数据卷新装。")
        backends = tuple(saved_backends.split(",")) if saved_backends else requested
        os.environ[BACKENDS] = ",".join(backends)
    install = action in ("up", "configure-login")
    if uses_oauth2():
        real = settings / "federation/connections.json"
        if demonstration() and saved_login == "oauth2-demo" and not directory(settings).is_dir():
            raise ValueError("OAuth 2.0 演示配置丢失，请恢复原目录")
        fresh = not existing and not (base / "login-mode").exists()
        switching = saved_login == "oauth2-demo"
        needs_wizard = install and (fresh or (action == "configure-login" and switching)) and not demonstration()
        if needs_wizard and not real.exists() and sys.stdin.isatty():
            _wizard(settings)
        if action in ("up", "plan", "configure-login", "rollback", "restart"):
            entry = preflight(settings, create=install)
            hosts = os.getenv("KBS_ALLOWED_HOSTS", "localhost,127.0.0.1,agentserver,gateway").split(",")
            hosts.append(urlsplit(entry["redirect_uri"]).hostname)
            os.environ["KBS_ALLOWED_HOSTS"] = ",".join(dict.fromkeys(hosts))
            log.info("OAuth 2.0 配置检查通过：KBS_AUTH_MODE=%s", choice)
    external = (settings / "enterprise-start.json").exists() or (base / "deploy").exists()
    if action == "up" and not external:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        login_marker = base / "login-mode"
        if not login_marker.exists() or saved_login != choice:
            tmp = login_marker.with_suffix("." + os.urandom(6).hex())
            private_write(tmp, choice + "\n")
            os.replace(tmp, login_marker)
        knowledge_marker = base / "knowledge-mode"
        if not knowledge_marker.exists():
            private_write(knowledge_marker, knowledge + "\n")
        if backends is not None:
            backends_marker = base / "backends-mode"
            if not backends_marker.exists():
                private_write(backends_marker, ",".join(backends) + "\n")


def directory(settings):
    return settings / ("enterprise/demo" if demonstration() else "federation")


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=check_config.unique_fields)
    except (OSError, ValueError, RecursionError):
        raise ValueError("无法读取登录配置，请检查 connections.json 的文件权限、JSON 格式和重复字段。") from None


def _demo(settings, create):
    port = int(os.getenv("KBS_DEMO_IDP_PORT", DEFAULT_PORT))
    web = int(os.getenv("KBS_USER_PORT", "15199"))
    if not 1024 <= port <= 65535 or port in (8770, web, int(os.getenv("KBS_MANAGER_PORT", "15200"))):
        raise ValueError("请设置独立的 KBS_DEMO_IDP_PORT，范围为 1024 至 65535")
    path = directory(settings)
    if not path.exists():
        sample = demo_idp.connections(port, web, intranet_profile=True, organization_id="workswarm")
        if not create:
            return sample
        settings.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            generated = Path(temp) / "generated"
            generated.mkdir(mode=0o700)
            private_write(generated / "connections.json", json.dumps(sample))
            demo_idp.init_employees(generated)
            generated.rename(path)
    config = _read(path / "connections.json")
    if not demo_idp.matches_demo(config, port, web, intranet_profile=True):
        raise ValueError("模拟认证配置已变化，请使用原端口或独立配置目录。")
    if not all(demo_idp.load_employees(path).values()):
        raise ValueError("Incomplete demo credentials")
    return config


def preflight(settings, *, create=False):
    """Run before model prompts, Docker builds or container changes. Never log client secrets."""
    real = settings / "federation/connections.json"
    if demonstration():
        if real.exists() or (settings / "enterprise-start.json").exists() or (settings / "enterprise/deploy").exists():
            raise ValueError("模拟认证不能与企业认证或外部部署包共用配置目录，请另设 KBS_SECRETS_DIR。")
        config = _demo(settings, create)
    else:
        if not real.is_file():
            raise ValueError(f"缺少企业认证配置 {real}。请在终端执行 ./kbsuite.sh configure-login，"
                             "或提前放入完整的 connections.json。外网独立演示请显式执行 "
                             "./kbsuite.sh --auth oauth2-demo")
        config = _read(real)
    entry = _validate(config)
    for service in ("manager", "authz"):
        ready = settings / f"enterprise/{service}.ready"
        if ready.is_file() and ready.read_text(encoding="utf-8").strip() != entry["organization_id"]:
            raise ValueError("员工所属组织与本次安装的 Manager 或知识授权不一致，请先核对组织及助手授权。")
    return entry


def read_connection(path):
    return _validate(_read(path / "connections.json"))


def _validate(config):
    try:
        entry, = config["connections"]
        origin_override = None if demonstration() else os.getenv("WORK_ORIGIN")
        web = origin_override or check_config.origin(entry.get("redirect_uri", ""), workbench=True) or ""
        errors = check_config.issues(config, web)
        if entry.get("surface", "user") != "user" or entry.get("flow", "server_code") != "server_code":
            errors.append("Expected user surface and server_code flow")
        if not errors and not demonstration() and not _provider(entry["issuer"]):
            errors.append("企业认证地址不能指向 Identity 容器自己的回环地址")
    except (KeyError, ValueError, AttributeError, TypeError):
        raise ValueError("connections.json 需包含一个完整的员工连接") from None
    if errors:
        raise ValueError("请检查 connections.json 中的配置，" + " / ".join(errors))
    return entry


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_entry(user, entry):
    """Check the actual browser entry without following the redirect or exchanging a code."""
    client = build_opener(ProxyHandler({}), _NoRedirect())
    with client.open(user, timeout=8) as response:
        if b'/employee-login.js' not in response.read(65536):
            raise ValueError("WorkSwarm is missing the employee login bootstrap")
    with client.open(f"{user}/employee-login.js", timeout=8) as response:
        if b'/idp/v1/auth/federation/employee-entry' not in response.read(16384):
            raise ValueError("Employee login script is unavailable")
    try:
        with client.open(f"{user}{CALLBACK}employee-entry", timeout=8):
            raise ValueError("Expected employee login redirect")
    except HTTPError as error:
        with error:
            location = error.headers.get("Location", "")
            if error.code != 303 or location.partition("?")[0] != entry["authorization_endpoint"]:
                raise ValueError("Identity did not redirect to the configured employee provider") from None
            fields = parse_qs(urlsplit(location).query)
            if fields.get("redirect_uri") != [entry["redirect_uri"]] or fields.get("client_id") != [entry["client_id"]]:
                raise ValueError("Unexpected employee OAuth callback or client")
