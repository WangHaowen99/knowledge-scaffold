"""First-boot tasks for an installation managed by this launcher."""

import importlib.util
import json
import os
import re
import subprocess
import time
from urllib.parse import urlencode, urljoin, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener

import employee
from enterprise_cli import run
from first_install import NATIVE, add_values, private_write, values


COMPOSE = NATIVE.parents[2]


def _provider_sql(settings):
    spec = importlib.util.spec_from_file_location("providers", COMPOSE / "dap/providers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        return module.provider_sql(settings)
    except module.MissingSettings as exc:
        raise ValueError(str(exc)) from None


def configure_dap(kb, model, *, preserve_existing=False):
    psql = [*kb, "exec", "-T", "dap-postgres", "psql", "-X", "-qAt", "-U", "deepanalyze",
            "-d", "deepanalyze", "-v", "ON_ERROR_STOP=1"]
    exists = run(*psql, "-c", "SELECT to_regclass('public.settings') IS NOT NULL", capture=True)
    if exists.stdout.strip() != b"t":
        run(*kb, "exec", "-T", "-e", "PGUSER=deepanalyze", "-e", "PGDATABASE=deepanalyze",
            "dap-postgres", "sh", "/opt/deepanalyze-schema/bootstrap-deepanalyze.sh", capture=True)
    elif preserve_existing:
        # Permission bundles revisit this database on every startup, including after manual model edits.
        configured = run(  # NOSONAR(S4721) Fixed query on the selected Compose project's DA database
            *psql, "-c", "SELECT EXISTS (SELECT 1 FROM settings WHERE key='providers' "
            "AND jsonb_array_length(value->'providers') > 0)", capture=True,
        )
        if configured.stdout.strip() == b"t":
            return
    sql = _provider_sql(model)
    sql += "\nINSERT INTO settings (key,value) VALUES ('auto_process','true'::jsonb) "
    sql += "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;\n"
    sql += (COMPOSE / "dap/zhparser.sql").read_text(encoding="utf-8")
    result = run(*psql, "--single-transaction", "-f", "-", data=sql.encode(), capture=True, check=False)
    if result.returncode:
        raise ValueError("DA knowledge initialization failed; check dap-postgres schema and extensions")


def configure_weknora(kb, settings):
    config = settings / "weknora.env"
    current = values(config)
    registration_disabled = current.get("WEKNORA_DISABLE_REGISTRATION") == "true"
    required = ("WEKNORA_API_KEY", "WEKNORA_CHAT_MODEL_ID", "WEKNORA_EMBEDDING_MODEL_ID")
    offline = bool(os.getenv("KBS_OFFLINE_BUNDLE"))
    if not registration_disabled or not all(current.get(key) for key in required):
        endpoint = urlunsplit(("http", "weknora-app:8080", "", "", ""))
        uid = ["--user", f"{os.getuid()}:{os.getgid()}"] if os.name != "nt" else ["--user", "0:0"]
        pull_flags = ["--pull", "never"] if offline else []
        run(  # NOSONAR(S4721) Fixed Compose bootstrap command for WeKnora.
            *kb, "run", "--rm", "--no-deps", *pull_flags, "-T", *uid, "--entrypoint", "python",
            "-v", f"{COMPOSE / 'weknora/bootstrap.py'}:/bootstrap.py:ro", "-v", f"{config}:/weknora.env",
            "--env-from-file", str(settings / "secrets.env"), "--env-from-file", str(config),
            "-e", f"WEKNORA_URL={endpoint}", "-e", "WEKNORA_ADMIN_EMAIL=kbgw-owner@example.com",
            "kb-gateway", "/bootstrap.py", "/weknora.env",
        )
        if not registration_disabled:
            add_values(config, {"WEKNORA_DISABLE_REGISTRATION": "true"})
    # Only the first launch changes the registration switch. Re-read env after provisioning.
    up_flags = ["--no-build", "--pull", "never"] if offline else []
    run(  # NOSONAR(S4721) Fixed Compose up command for weknora-app.
        *kb, "up", "-d", "--no-deps", *up_flags, "--wait", "weknora-app",
    )


def initialize_knowledge(kb, settings, model, start, timeout):
    directory = settings / "enterprise"
    dap_enabled = not employee.authz_enabled() or "dap" in employee.knowledge_backends()
    if dap_enabled and not (directory / "dap.ready").exists():
        start(kb, ("dap-postgres",), timeout)
        configure_dap(kb, model)
        private_write(directory / "dap.ready", "1\n")
    weknora = not employee.authz_enabled() or "weknora" in employee.knowledge_backends()
    if weknora and not (directory / "weknora.ready").exists():
        start(kb, ("weknora-postgres", "weknora-redis", "weknora-docreader", "weknora-app"), timeout)
        configure_weknora(kb, settings)
        private_write(directory / "weknora.ready", "1\n")


def _admin_token(app, directory, script, group, local_user):
    # Identity seeding is idempotent, so repeat the installation's organization and local-user choice.
    identity = {"phase": "identity", "password": values(directory / "enterprise.env")["ADMIN_PASSWORD"],
                "organization_id": group, "local_user": local_user}
    result = run(*app, "exec", "-T", "identity", "python", "-c", script,
                 data=json.dumps(identity).encode(), capture=True)
    return json.loads(result.stdout)


def initialize_manager(app, settings, platform, model):
    directory = settings / "enterprise"
    group = organization(settings)
    if (directory / "manager.ready").exists():
        return
    services = platform["services"]
    gateway = services["user-web"]["environment"]["GATEWAY_URL"]
    script = (NATIVE / "seed.py").read_text(encoding="utf-8")
    local_user = employee.local_user_enabled()
    # Keep the admin password in Identity and the model key in Manager. Only
    # the launcher's private pipes carry the short-lived grant between them.
    seed = {"access_token": _admin_token(app, directory, script, group, local_user), "gateway": gateway,
            "organization_id": group, "local_user": local_user,
            "base": model["KBS_LLM_BASE_URL"], "key": model["KBS_LLM_API_KEY"],
            "name": model.get("DA_KB_CHAT_MODEL") or "qwen-plus",
            "image": services["agentserver"]["image"]}
    command = [*app, "exec", "-T", "manager", "python", "-c", script]
    run(*command, data=json.dumps(dict(seed, phase="create")).encode())
    # The create API requires a nonempty host even with Runtime off; PATCH
    # maps "" to NULL. Also handle an interrupted install using the old sentinel.
    run(*app, "exec", "-T", "postgres", "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres",
        "-d", "manager", "-c", "UPDATE instance_info SET runtime_host = '' WHERE cluster_id = 'workswarm' "
        "AND runtime_host IN ('https://runtime-disabled.invalid', 'http://runtime-disabled:8080')")
    run(*command, data=json.dumps(dict(seed, phase="grant")).encode())
    private_write(directory / "manager.ready", group + "\n")


HUB_SOURCE_MARKERS = {"skill": "skill-source.ready", "connector": "connector-source.ready"}


def connect_hub_sources(app, settings, platform, log):
    """Offer each managed SkillHub catalog on the default assistant once; the administrator owns it afterwards."""
    directory = settings / "enterprise"
    pending = [kind for kind, name in HUB_SOURCE_MARKERS.items() if not (directory / name).exists()]
    if not pending or "skillhub" not in platform.get("networks", {}):
        return
    script = (NATIVE / "seed.py").read_text(encoding="utf-8")
    state = "1\n"
    try:
        token = _admin_token(app, directory, script, organization(settings), employee.local_user_enabled())
        run(*app, "exec", "-T", "manager", "python", "-c", script,
            data=json.dumps({"phase": "sources", "kinds": pending, "access_token": token}).encode())
    except (subprocess.SubprocessError, OSError, KeyError, ValueError):
        if not (directory / "access.ready").exists():
            raise
        # The initial admin password may have changed since installation. Try once, never lock the account.
        log.warning("Enterprise marketplace sources not configured automatically; add them in Manager "
                    "as described in private-hub/README.md.")
        state = "manual\n"
    for kind in pending:
        private_write(directory / HUB_SOURCE_MARKERS[kind], state)


def verify_first_access(settings, user_url, timeout):
    """Exercise the real user login and grant once. Later passwords belong to the user."""
    directory = settings / "enterprise"
    marker = directory / "access.ready"
    if employee.uses_oauth2() and employee.federation_only_enabled(internal=True):
        employee.check_entry(user_url, employee.preflight(settings))
        if not marker.exists():
            private_write(marker, "1\n")
        return
    if employee.external_oauth2():
        if not marker.exists():
            private_write(marker, "1\n")
        return
    if marker.exists():
        return
    password = values(directory / "enterprise.env")["USER_PASSWORD"]
    form = urlencode({"username": "user1", "password": password}).encode()
    client = build_opener(ProxyHandler({}))
    with client.open(urljoin(user_url, "/idp/v1/auth/token?surface=user"), data=form, timeout=15) as response:
        session = json.load(response)
    try:
        request = Request(urljoin(user_url, "/manager-api/v1/user-console/agent-contexts"),
                          headers={"Authorization": "Bearer " + session["access_token"]})
        deadline = time.monotonic() + timeout
        while True:
            with client.open(request, timeout=15) as response:
                contexts = json.load(response)["data"]["contexts"]
            if any(item.get("cluster_id") == "workswarm" for item in contexts):
                break
            if time.monotonic() >= deadline:
                raise ValueError("user1 has no WorkSwarm assistant. Check Manager instance grants before retrying.")
            time.sleep(2)
    finally:
        logout = Request(urljoin(user_url, "/idp/v1/auth/logout"), headers={"Content-Type": "application/json"},
                         data=json.dumps({"refresh_token": session["refresh_token"]}).encode())
        with client.open(logout, timeout=15):
            pass
    private_write(marker, "1\n")


def organization(settings):
    return employee.preflight(settings)["organization_id"] if employee.uses_oauth2() else "workswarm"


def manual_supported(settings):
    """Login-only demonstrations have no parser or embedding model."""
    config = values(settings / "secrets.env")
    return all(config.get(field) != "login-only" for field in ("DA_KB_CHAT_MODEL", "DA_KB_EMBED_MODEL"))


def ensure_manual(kb, knowledge, timeout, log, *, abandon_pending=None):
    env = knowledge["services"]["kb-gateway"].get("environment", {})
    if env.get("KBGW_MANUAL_ENABLED") != "true" or env.get("KBGW_AUTHZ_MODE") != "enforce":
        if abandon_pending:
            raise ValueError("Cannot recover a manual receipt when the manual is disabled")
        log.info("System manual disabled: requires managed DA, enforced authorization and model settings.")
        return
    command = [*kb, "exec", "-T", "kb-gateway", "python", "-B", "-m", "kb_gateway.manuals"]
    if abandon_pending:
        if not re.fullmatch("manual-[0-9a-f]{32}", abandon_pending):
            raise ValueError("Invalid manual recovery reference")
        run(*command, "--abandon-pending", abandon_pending, timeout=timeout + 15)
    log.info("Verifying bundled DA user manual")
    run(*command, str(timeout), timeout=timeout + 15)


def initialize_authorization(kb, settings):
    """Make the configured organization manageable before the first employee visits a library."""
    if not employee.authz_enabled():
        return
    marker = settings / "enterprise/authz.ready"
    if marker.exists():
        return
    group = organization(settings)
    # Match Enterprise.session's first-visit defaults. Never create an employee,
    # issue an artificial session, grant access or reset a customer's policy.
    sql = """
        INSERT INTO enterprise_tenants(tenant_id, group_id)
        VALUES (:'org', :'org') ON CONFLICT DO NOTHING;
        INSERT INTO enterprise_spaces(tenant_id, space_id, backend_id, name)
        VALUES (:'org', 'dap_default', 'dap', '默认空间') ON CONFLICT DO NOTHING;
    """
    run(  # NOSONAR(S4721) Fixed Compose command, psql quotes the organization as a SQL literal.
        *kb, "exec", "-T", "authz-postgres", "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
        "-v", "org=" + group, "-U", "authz", "-d", "authz", "--single-transaction", "-f", "-",
        data=sql.encode(), capture=True,
    )
    private_write(marker, group + "\n")
