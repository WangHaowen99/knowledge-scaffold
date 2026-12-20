"""Render the actual Docker Compose overlays with synthetic configuration only."""
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from unittest.mock import MagicMock, patch
from urllib.parse import urlunsplit

import pytest

HERE = Path(__file__).resolve().parents[1] / "swarm/enterprise"
WEKNORA_SECRETS = ("WEKNORA_DB_PASSWORD", "WEKNORA_REDIS_PASSWORD", "WEKNORA_AES_KEY",
                   "WEKNORA_JWT_SECRET", "WEKNORA_ADMIN_PASSWORD")
WEKNORA_OUTPUTS = ("WEKNORA_API_KEY", "WEKNORA_CHAT_MODEL_ID", "WEKNORA_EMBEDDING_MODEL_ID")
WEKNORA_SERVICES = ("weknora-postgres", "weknora-redis", "weknora-docreader", "weknora-app", "weknora-adapter")
ADMIN_URL = "AUTHZ_ADMIN_WEKNORA_ADAPTER_URL"
ADMIN_ADAPTER_ENV = "AUTHZ_ADMIN_WEKNORA_ADAPTER_KEY"
WEKNORA_KEY = "KBGW_WEKNORA_ADAPTER_KEY"
WEKNORA_URL = urlunsplit(("http", "weknora-adapter:8080", "", "", ""))
spec = importlib.util.spec_from_file_location("authorized_start", HERE / "start.py")
start = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(HERE), *sys.path]):
    spec.loader.exec_module(start)


def credentials(path, *names):
    path.write_text("".join(f"{name}={secrets.token_hex(16)}\n" for name in names))


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("KBS_SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("KBS_PROJECT", "kb-suite")
    monkeypatch.setenv("KBS_ENTERPRISE_PROJECT", "example")
    for name in ("KBS_AUTHZ_INIT", "KBS_AUTHZ_BACKENDS", "KBS_AUTHZ_ENABLED_BACKENDS", ADMIN_URL, ADMIN_ADAPTER_ENV):
        monkeypatch.setenv(name, "synthetic")
    deploy = tmp_path / "enterprise/deploy"
    deploy.mkdir(parents=True)
    (deploy / "enterprise.env").touch()
    services = {name: {"image": f"example/{name}:local"} for name in start.PLATFORM}
    services["user-web"]["ports"] = ["5101:5173"]
    services["manager-web"]["ports"] = ["5102:5273"]
    services["agentserver"]["environment"] = {"AGENT_HTTP_PORT": "8003"}
    services["gateway"]["environment"] = {"WEB_PORT": "8004"}
    (deploy / "compose.yaml").write_text(json.dumps({
        "name": "example", "services": services, "volumes": {"agent-home": {}},
    }))
    credentials(tmp_path / "secrets.env", "DA_ENGINE_SECRET", "KBS_LLM_API_KEY")
    with (tmp_path / "secrets.env").open("a") as env:
        env.write("KBS_LLM_BASE_URL=https://example.org/v1\n")
    credentials(tmp_path / "keys.env", "KBS_PLUGIN_KEY", "KBS_DA_KEY", "KBS_MCP_KEY")
    credentials(tmp_path / "enterprise-authz.env", "AUTHZ_DB_PASSWORD", "AUTHZ_ACCESS_KEY",
                "AUTHZ_ADMIN_KEY", "AUTHZ_MEMBERSHIP_KEY")
    return tmp_path


@pytest.mark.parametrize("names", [[], "dap", None, ["unknown"], ["dap", "dap"], ["weknora", "weknora"], [{}]])
def test_invalid_selection_is_refused(settings, names):
    (settings / "enterprise-start.json").write_text(json.dumps({"knowledge_backends": names}))
    with pytest.raises(ValueError, match="knowledge_backends"):
        start.projects(settings)


def test_does_not_fall_back_to_private_acl(settings):
    with pytest.raises(ValueError, match="knowledge_backends"):
        start.projects(settings)


def test_external_weknora_uses_config_dir_without_builtin_install(settings, monkeypatch):
    (settings / "enterprise-start.json").write_text(json.dumps({"knowledge_backends": ["weknora"]}))
    monkeypatch.setenv("KBS_PRIVATE_SKILLHUB", "off")
    monkeypatch.setattr(sys, "argv", ["start.py", str(settings), "up"])
    monkeypatch.setattr(start, "projects", lambda *args, **kwargs: (["app"], ["kb"]))
    launch = MagicMock()
    monkeypatch.setattr(start, "start", launch)
    start.main()
    launch.assert_called_once_with(["app"], ["kb"], plan_only=False, backends=["weknora"],
                                   config_dir=settings, desktop_cleared=False)


def test_existing_providers_left_untouched(monkeypatch):
    run = MagicMock(return_value=subprocess.CompletedProcess([], 0, stdout=b"t\n"))
    monkeypatch.setattr(start.provision, "run", run)
    start.provision.configure_dap(["compose"], {}, preserve_existing=True)
    assert run.call_count == 2
    assert all("SELECT" in call.args[-1] and not call.kwargs.get("data") for call in run.call_args_list)


def test_manager_spa_fallback_is_not_a_ready_console(monkeypatch):
    opener = MagicMock()
    responses = []
    for status in (200, 200, 401, 200):
        response = MagicMock()
        response.__enter__.return_value.status = status
        response.__enter__.return_value.read.return_value = b"<title>Manager</title>"
        responses.append(response)
    opener.open.side_effect = responses
    monkeypatch.setattr(start, "build_opener", lambda *_: opener)
    with pytest.raises(ValueError, match="template mount"):
        start.wait_http("http://127.0.0.1:5101", "http://127.0.0.1:5102", 5, authorized=True)


def bootstrap(tmp_path):
    env = dict(os.environ, KBS_SECRETS_DIR=tmp_path.as_posix())
    script = HERE.parents[1] / "kbsuite.sh"
    if os.name == "nt":
        # Windows cannot execute the shell script via its shebang.
        shell = Path(shutil.which("git.exe")).parents[1] / "bin/bash.exe"
        command = [str(shell), script.as_posix()]
    else:
        command = [str(script)]
    subprocess.run(  # NOSONAR(S4721) Absolute repository script path and fixed bootstrap action
        [*command, "bootstrap-enterprise-authz"], env=env, check=True,
    )
    return {path.name: path.read_bytes() for path in tmp_path.glob("*.env")}


def test_bootstrap_is_idempotent(tmp_path):
    first = bootstrap(tmp_path)
    assert set(first) == {"enterprise-authz.env", "keys.env", "gateway.env", "da-platform.env"}
    assert first == bootstrap(tmp_path)
    assert len(first["enterprise-authz.env"].splitlines()) == 4


def test_bootstrap_adds_weknora_once(tmp_path):
    spec_file = tmp_path / "enterprise-start.json"
    spec_file.write_text(json.dumps({"knowledge_backends": ["dap"]}))
    previous = bootstrap(tmp_path)
    assert "weknora.env" not in previous and WEKNORA_KEY.encode() not in previous["gateway.env"]
    spec_file.write_text(json.dumps({"knowledge_backends": ["dap", "weknora"]}))
    first = bootstrap(tmp_path)
    assert first == bootstrap(tmp_path)
    assert first["gateway.env"].startswith(previous["gateway.env"])
    assert start.first_install.values(tmp_path / "gateway.env")[WEKNORA_KEY]
    values = start.first_install.values(tmp_path / "weknora.env")
    assert all(values[name] for name in WEKNORA_SECRETS)
    password = values["WEKNORA_ADMIN_PASSWORD"]
    assert 8 <= len(password) <= 32
    assert all(any(check(c) for c in password) for check in (str.isupper, str.islower, str.isdigit))
    assert not password.isalnum()
    assert not set(WEKNORA_OUTPUTS).intersection(values)


@pytest.mark.parametrize("missing", [None, *WEKNORA_OUTPUTS, "WEKNORA_DISABLE_REGISTRATION"])
def test_weknora_retries_only_incomplete_bootstrap(settings, missing, monkeypatch):
    config = settings / "weknora.env"
    credentials(config, *WEKNORA_SECRETS, *(name for name in WEKNORA_OUTPUTS if name != missing))
    if missing != "WEKNORA_DISABLE_REGISTRATION":
        start.first_install.add_values(config, {"WEKNORA_DISABLE_REGISTRATION": "true"})
    run = MagicMock()
    monkeypatch.setattr(start.provision, "run", run)
    start.provision.configure_weknora(["compose"], settings)
    assert sum("/bootstrap.py" in call.args for call in run.call_args_list) == int(missing is not None)
    assert config.read_text().count("WEKNORA_DISABLE_REGISTRATION=true") == 1


def render(cmd):
    return json.loads(start.run(*cmd, "config", "--format", "json", capture=True).stdout)


def deployment(settings, names):
    (settings / "enterprise-start.json").write_text(json.dumps({"knowledge_backends": names}))
    # A previously enabled backend can leave credentials and legacy settings on disk.
    credentials(settings / "gateway.env", WEKNORA_KEY, "KBGW_DAP_ADAPTER_KEY", "KBGW_OJW_ADAPTER_KEY")
    (settings / "weknora-authz.env").write_text("WEKNORA_AUTHZ_SYNC_ENABLED=true\nLEGACY_SENTINEL=synthetic\n")
    if "weknora" in names:
        credentials(settings / "weknora.env", *WEKNORA_SECRETS)
    if "dap" in names:
        credentials(settings / "da-platform.env", "DAP_DB_PASSWORD")
    app, kb = start.projects(settings)
    return app, kb, render(app), render(kb)


def check_rendered_backends(knowledge, names):
    services = knowledge["services"]
    assert services["authz"]["environment"]["AUTHZ_ENABLED_BACKENDS"] == ",".join(names)
    assert set(services["authz-admin"]["networks"]) == {"default", "enterprise"}
    assert knowledge["networks"]["authorization"]["internal"]
    for name in ("authz-postgres", "openfga"):
        assert set(services[name]["networks"]) == {"authorization"}
    for name in start.PROVIDERS:
        assert (f"{name}-adapter" in services) == (name in names)
    entries = json.loads(knowledge["configs"]["enterprise-backends"]["content"])["backends"]
    priority = [name for name in ("dap", "weknora", "ojw") if name in names]
    assert [e["id"] for e in entries] == priority
    assert [e["id"] for e in entries if e["default"]] == priority[:1]
    assert all(e["authz"] for e in entries)
    admin = services["authz-admin"]["environment"]
    enabled = {n for n in services if n.startswith("weknora")}
    if "weknora" not in names:
        assert not enabled
        assert admin[ADMIN_URL] == admin[ADMIN_ADAPTER_ENV] == ""
        return
    assert enabled == set(WEKNORA_SERVICES)
    entry = next(e for e in entries if e["id"] == "weknora")
    assert entry["id_prefix"] == "wk_" and entry["credential_env"] == WEKNORA_KEY
    assert admin[ADMIN_URL] == entry["base_url"] == WEKNORA_URL
    adapter = services["weknora-adapter"]["environment"]
    gateway_key = services["kb-gateway"]["environment"][WEKNORA_KEY]
    assert admin[ADMIN_ADAPTER_ENV] == gateway_key == adapter["WEKNORA_ADAPTER_KEY"]
    assert adapter["WEKNORA_AUTHZ_SYNC_ENABLED"] == "false"
    assert adapter["WEKNORA_TENANT_KEYS"] == adapter["WEKNORA_ADMIN_TENANT_KEYS"] == ""
    assert adapter["WEKNORA_AUTHZ_ADMIN_KEY"] == "" and "LEGACY_SENTINEL" not in adapter


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
@pytest.mark.parametrize("names", [
    ["dap"], ["ojw"], ["ojw", "dap"], ["weknora"], ["dap", "weknora"], ["ojw", "weknora"],
    ["dap", "weknora", "ojw"], ["ojw", "weknora", "dap"],
])
def test_knowledge_deployment(settings, names, monkeypatch):
    app, kb, platform, knowledge = deployment(settings, names)
    start.check_networks(platform, knowledge)
    start.check_authorization(platform, knowledge, names)
    check_rendered_backends(knowledge, names)
    services = knowledge["services"]
    target = platform["services"]["manager-web"]["environment"]["MANAGER_WEB_AUTHZ_ADMIN_TARGET"]
    assert target == "http://authz-admin:8080"  # NOSONAR(S5332) Internal Compose route asserted offline
    for name in start.AUTHORIZATION:
        assert not services[name].get("ports")
    assert not services["authz-admin"].get("build")
    assert "AUTHZ_ADMIN_KEY" not in services["kb-gateway"]["environment"]
    assert "AUTHZ_ACCESS_KEY" not in services["authz-admin"]["environment"]
    calls = []
    compose_run = start.run
    outputs = {field: secrets.token_hex(16) for field in WEKNORA_OUTPUTS}

    def record(*args, **kwargs):
        calls.append(args)
        if "/bootstrap.py" in args:
            start.first_install.add_values(settings / "weknora.env", outputs)
        if "up" in args and "weknora-adapter" in args:
            # Render the exact Compose command used after bootstrap, without starting containers.
            result = compose_run(*args[:args.index("up")], "config", "--format", "json", capture=True)
            refreshed = json.loads(result.stdout)["services"]
            assert refreshed["weknora-app"]["environment"]["DISABLE_REGISTRATION"] == "true"
            adapter = refreshed["weknora-adapter"]["environment"]
            assert all(adapter[name] == value for name, value in outputs.items())
        if "ps" in args:
            return subprocess.CompletedProcess(args, 0, stdout=args[-1].encode())
        if "{{.Image}}" in args:
            images = [f"image-{name}" for name in args[args.index("{{.Image}}") + 1:]]
            return subprocess.CompletedProcess(args, 0, stdout="\n".join(images).encode())
        return subprocess.CompletedProcess(args, 0, stdout=b"")
    monkeypatch.setattr(start, "run", record)
    monkeypatch.setattr(start.provision, "run", record)
    configure = MagicMock(wraps=start.provision.configure_weknora)
    monkeypatch.setattr(start.provision, "configure_weknora", configure)
    monkeypatch.setattr(start, "read_project", lambda cmd, _: platform if cmd == app else knowledge)
    ready = MagicMock()
    monkeypatch.setattr(start, "wait_http", ready)
    monkeypatch.setattr(start, "missing_builds", lambda *args: [])
    local = MagicMock()
    running = MagicMock()
    monkeypatch.setattr(start.verify_control_plane, "verify_local_images", local)
    monkeypatch.setattr(start.verify_control_plane, "verify", running)
    start.start(app, kb, backends=names, config_dir=settings)
    controls = ("identity", "manager", "manager-web")
    local.assert_called_once_with({key: platform["services"][key]["image"] for key in controls})
    running.assert_called_once_with({key: f"image-{key}" for key in controls})
    assert ready.call_args.kwargs == {"authorized": True, "check_identity": False}
    stages = [cmd[-1] for cmd in calls if "up" in cmd or "run" in cmd]
    assert stages.index("authz-postgres") < stages.index("authz-migrate") < stages.index("authz-admin")
    assert stages.index("authz-admin") < stages.index("manager-web") < stages.index("user-web")
    if "weknora" in names:
        configure.assert_called_once_with(kb, settings)
        bootstrap_index = next(i for i, cmd in enumerate(calls) if "/bootstrap.py" in cmd)
        assert calls[bootstrap_index - 1][-4:] == WEKNORA_SERVICES[:-1]
        assert calls[bootstrap_index + 1][-1] == "weknora-app"
        assert any("up" in cmd and "weknora-adapter" in cmd for cmd in calls[bootstrap_index + 2:])
        assert stages.index("authz-admin") < stages.index("weknora-app") < stages.index("manager-web")
        if "dap" in names:
            assert stages.index("dap-postgres") < stages.index("weknora-app")
    else:
        configure.assert_not_called()
    assert any("bootstrap-deepanalyze.sh" in cmd[-1] for cmd in calls) == ("dap" in names)
    assert all("--no-recreate" not in cmd for cmd in calls if "up" in cmd)
    calls.clear()
    running.side_effect = ValueError("stale control plane")
    with pytest.raises(ValueError, match="stale control plane"):
        start.start(app, kb, backends=names, config_dir=settings)
    assert not any("user-web" in cmd for cmd in calls if "up" in cmd)
    calls.clear()
    local.side_effect = ValueError("unqualified image")
    with pytest.raises(ValueError, match="unqualified image"):
        start.start(app, kb, backends=names, config_dir=settings)
    assert not any("up" in cmd for cmd in calls)


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
def test_rejects_unsafe_authorization(settings):
    names = ["dap", "weknora", "ojw"]
    _, _, platform, knowledge = deployment(settings, names)
    services = knowledge["services"]
    start.check_authorization(platform, knowledge, names)
    for name in names:
        adapter = services[f"{name}-adapter"]
        for exposure in ({"ports": [{"target": 8080, "published": "8080"}]}, {"network_mode": "host"}):
            with patch.dict(adapter, exposure), pytest.raises(ValueError, match="private Compose network"):
                start.check_authorization(platform, knowledge, names)
    for service, field, value, error in (
        ("authz", "AUTHZ_ENABLED_BACKENDS", "dap", "AUTHZ_ENABLED_BACKENDS"),
        ("authz-admin", ADMIN_ADAPTER_ENV, "synthetic", "authz-admin"),
        ("authz-admin", ADMIN_URL, "", "authz-admin"),
        ("weknora-postgres", "POSTGRES_PASSWORD", "", "credentials"),
        ("weknora-app", "SYSTEM_AES_KEY", "", "credentials"),
        ("weknora-app", "JWT_SECRET", "", "credentials"),
        ("weknora-app", "REDIS_PASSWORD", "", "credentials"),
        ("weknora-adapter", "WEKNORA_ID_PREFIX", "weknora_", "prefix"),
        ("weknora-adapter", "WEKNORA_ADAPTER_KEY", "synthetic", "adapter credentials"),
        ("weknora-adapter", "WEKNORA_AUTHZ_SYNC_ENABLED", "true", "disabled"),
        ("weknora-adapter", "WEKNORA_TENANT_KEYS", "synthetic", "disabled"),
        ("weknora-adapter", "WEKNORA_ADMIN_TENANT_KEYS", "synthetic", "disabled"),
        ("weknora-adapter", "WEKNORA_AUTHZ_ADMIN_KEY", "synthetic", "disabled"),
    ):
        with patch.dict(services[service]["environment"], {field: value}), pytest.raises(ValueError, match=error):
            start.check_authorization(platform, knowledge, names)
    services["kb-gateway"]["environment"]["KBGW_AUTHZ_MODE"] = "off"
    with patch.object(start.LOG, "warning") as warning:
        start.check_authorization(platform, knowledge, names)
    warning.assert_called_once()


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
def test_rejects_weknora_admin_settings_when_disabled(settings):
    _, _, platform, knowledge = deployment(settings, ["ojw"])
    admin = knowledge["services"]["authz-admin"]["environment"]
    for field in (ADMIN_URL, ADMIN_ADAPTER_ENV):
        with patch.dict(admin, {field: "synthetic"}), pytest.raises(ValueError, match="Unexpected WeKnora"):
            start.check_authorization(platform, knowledge, ["ojw"])


@pytest.mark.skipif(os.environ.get("KBS_TEST_AUTHZ_DOCKER") != "1", reason="opt-in isolated containers")
def test_isolated_authz_database(settings, monkeypatch):
    # Extract only the private database network and its three services. No host ports or shared volumes.
    project = "authz-test-" + secrets.token_hex(8)
    monkeypatch.setenv("KBS_PROJECT", project)
    credentials(settings / "gateway.env", "KBGW_OJW_ADAPTER_KEY")
    _, kb = start.projects(settings, {"knowledge_backends": ["ojw"]})
    services = ("authz-postgres", "authz-migrate", "openfga")
    config = json.loads(start.run(*kb, "config", "--format", "json", capture=True).stdout)
    private = {
        "services": {name: config["services"][name] for name in services},
        "volumes": {"enterprise-authz-db": {}}, "networks": {"authorization": {"internal": True}},
    }
    command = [*start.compose_command(), "-p", project, "-f", "-"]
    def compose(*args):
        return start.run(*command, *args, data=json.dumps(private).encode(), capture=True).stdout
    try:
        compose("up", "-d", "--pull", "never", "--wait", "--wait-timeout", "60", "authz-postgres")
        for _ in range(2):
            compose("run", "--rm", "--no-deps", "--pull", "never", "authz-migrate")
        compose("up", "-d", "--pull", "never", "--wait", "--wait-timeout", "30", "openfga")
        tables = compose("exec", "-T", "authz-postgres", "psql", "-U", "authz", "-d", "openfga",
                         "-Atc", "SELECT to_regclass('public.tuple') IS NOT NULL")
        assert tables.strip() == b"t"
    finally:
        compose("down", "--volumes", "--timeout", "3")


@pytest.mark.skipif(not os.environ.get("KBS_TEST_DAP_IMAGE"), reason="opt-in local DA database image")
def test_isolated_dap_bootstrap(settings, monkeypatch):
    project = "dap-test-" + secrets.token_hex(8)
    monkeypatch.setenv("KBS_PROJECT", project)
    monkeypatch.setenv("DAP_PG_IMAGE", os.environ["KBS_TEST_DAP_IMAGE"])
    credentials(settings / "gateway.env", "KBGW_DAP_ADAPTER_KEY")
    credentials(settings / "da-platform.env", "DAP_DB_PASSWORD")
    _, kb = start.projects(settings, {"knowledge_backends": ["dap"]})
    config = json.loads(start.run(*kb, "config", "--format", "json", capture=True).stdout)
    db = config["services"]["dap-postgres"]
    assert not db.get("ports") and all(v["type"] == "volume" for v in db["volumes"])
    db.pop("profiles", None)
    spec_file = settings / "database.json"
    spec_file.write_text(json.dumps({"services": {"dap-postgres": db}, "networks": {"dap": {"internal": True}},
                                     "volumes": {"dap-pg": {}}}))
    spec_file.chmod(0o600)
    command = [*start.compose_command(), "-p", project, "-f", str(spec_file)]
    try:
        start.run(*command, "up", "-d", "--pull", "never", "--wait", "--wait-timeout", "60")
        model = config["services"]["da-engine"]["environment"]
        start.provision.configure_dap(command, model, preserve_existing=True)
        start.provision.configure_dap(command, {}, preserve_existing=True)
        query = "SELECT key FROM settings WHERE (key='auto_process' AND value='true'::jsonb) OR " \
                "(key='providers' AND value->'defaults'->>'embedding'='remote-embedding') ORDER BY key"
        result = start.run(*command, "exec", "-T", "dap-postgres", "psql", "-U", "deepanalyze",
                           "-d", "deepanalyze", "-Atc", query, capture=True)
        assert result.stdout.splitlines() == [b"auto_process", b"providers"]
    finally:
        start.run(*command, "down", "--volumes", "--timeout", "3")


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
def test_builtin_weknora_backend_selection_renders_and_locks(tmp_path, monkeypatch):
    employee = start.employee
    monkeypatch.setenv(employee.AUTHZ_MODE, "on")
    monkeypatch.setenv(employee.BACKENDS, "dap,weknora")
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://model.example.net/v1")
    monkeypatch.setenv("KBS_LLM_API_KEY", secrets.token_urlsafe(24))
    monkeypatch.setenv("KBS_SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("KBS_PROJECT", "kb-suite")
    monkeypatch.setenv("KBS_ENTERPRISE_PROJECT", "example")
    for name in ("KBS_AUTHZ_INIT", "KBS_AUTHZ_BACKENDS", "KBS_AUTHZ_ENABLED_BACKENDS", ADMIN_URL, ADMIN_ADAPTER_ENV):
        monkeypatch.setenv(name, "synthetic")
    login = lambda action="up": employee.configure(tmp_path, action, start.LOG)  # noqa: E731
    login()
    assert (tmp_path / "enterprise/backends-mode").read_text().strip() == "dap,weknora"
    assert start.options_for(tmp_path) == {"knowledge_backends": ("dap", "weknora")}
    start.first_install.prepare(tmp_path)
    gateway = start.first_install.values(tmp_path / "gateway.env")
    assert gateway[WEKNORA_KEY] and gateway["KBGW_DAP_ADAPTER_KEY"]
    assert start.first_install.values(tmp_path / "weknora.env")["WEKNORA_DB_PASSWORD"]
    app, kb = [start.read_project(cmd, names) for cmd, names in zip(start.projects(tmp_path), start.managed_groups())]
    start.check_networks(app, kb)
    start.check_authorization(app, kb, ("dap", "weknora"))
    ids = [row["id"] for row in json.loads(kb["configs"]["enterprise-backends"]["content"])["backends"]]
    assert ids == ["dap", "weknora"]
    assert {"weknora-app", "weknora-adapter", "weknora-postgres"} <= set(kb["services"])
    admin = kb["services"]["authz-admin"]["environment"]
    assert admin[ADMIN_URL] == WEKNORA_URL and admin[ADMIN_ADAPTER_ENV] == gateway[WEKNORA_KEY]
    monkeypatch.setenv(employee.BACKENDS, "dap")
    with pytest.raises(ValueError, match="KBS_KNOWLEDGE_BACKENDS"):
        login()


def test_legacy_release_records_default_to_dap_only():
    legacy = {"images": {"kb-gateway": "x", "authz": "y"}}
    assert start.releases.release_backends(start, legacy) == ("dap",)
    assert start.releases.release_backends(
        start, {"images": {"kb-gateway": "x", "authz": "y"}, "backends": ["dap", "weknora"]}) == ("dap", "weknora")
    assert start.releases.release_backends(start, {"images": {}}) == ()


def test_weknora_ssrf_allows_configured_model_hosts(settings, monkeypatch):
    monkeypatch.delenv("KBS_MINERU_SSRF_ALLOW", raising=False)
    (settings / "secrets.env").write_text(
        "KBS_LLM_BASE_URL=https://llm.intranet.example/v1\nKBS_LLM_API_KEY=x\nDA_ENGINE_SECRET=y\n")
    (settings / "weknora.env").write_text("WEKNORA_EMBED_BASE_URL=https://embed.intranet.example/v1\n")
    hosts = start.weknora_ssrf_hosts(settings).split(",")
    assert "host.docker.internal" in hosts
    assert "llm.intranet.example" in hosts and "embed.intranet.example" in hosts
    monkeypatch.setenv("KBS_MINERU_SSRF_ALLOW", "mineru.internal")
    hosts = start.weknora_ssrf_hosts(settings).split(",")
    assert hosts[0] == "mineru.internal" and "llm.intranet.example" in hosts
