"""Employee login on a clean built-in installation. No real OAuth credentials or servers."""

from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlencode

import pytest

HERE = Path(__file__).resolve().parents[1] / "swarm/enterprise"
with patch.object(sys, "path", [str(HERE), *sys.path]):
    import employee
    import first_install
    import releases
    import start
    from native import seed


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    # Restore even the keys written to os.environ by the CLI itself.
    with patch.dict(os.environ, KBS_SECRETS_DIR=str(tmp_path), KBS_ENTERPRISE_PROJECT="test-entry",
                    KBS_PROJECT="test-entry-kb"):
        for name in (employee.MODE, "WORK_ORIGIN", "KBS_DEMO_IDP_PORT", "KBS_USER_PORT", "KBS_MANAGER_PORT",
                     "IDENTITY_FEDERATION_ONLY", "KBS_LLM_BASE_URL", "KBS_LLM_API_KEY", "DOCKER_DEFAULT_PLATFORM",
                     "KBGW_AUTHZ_MODE", "KBS_ALLOWED_HOSTS", employee.AUTHZ_MODE, "KBS_LOGIN_MODE"):
            os.environ.pop(name, None)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
        try:
            yield
        finally:
            monkeypatch.undo()


def test_system_manual_only_runs_for_managed_da_and_enforced_permissions(tmp_path):
    provision = start.provision
    assert provision.manual_supported(tmp_path)
    (tmp_path / "secrets.env").write_text("DA_KB_EMBED_MODEL=login-only\n", encoding="utf-8")
    assert not provision.manual_supported(tmp_path)
    gateway = {}
    config = {"services": {"kb-gateway": gateway}}
    with patch.object(provision, "run") as run:
        provision.ensure_manual(["compose"], config, 90, Mock())
        gateway["environment"] = {"KBGW_MANUAL_ENABLED": "true", "KBGW_AUTHZ_MODE": "shadow"}
        provision.ensure_manual(["compose"], config, 90, Mock())
        run.assert_not_called()
        gateway["environment"]["KBGW_AUTHZ_MODE"] = "enforce"
        provision.ensure_manual(["compose"], config, 90, Mock())
        run.assert_called_once_with("compose", "exec", "-T", "kb-gateway", "python", "-B", "-m",
                                    "kb_gateway.manuals", "90", timeout=105)


def login(path, action="up"):
    employee.configure(path, action, start.LOG)


def enter(monkeypatch, answers, key=None):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", Mock(side_effect=answers))
    monkeypatch.setattr(employee.getpass, "getpass", Mock(return_value=key))


def enterprise_config(tmp_path, monkeypatch, origin="https://desk.example.net"):
    secret = secrets.token_urlsafe(28)
    invalid = "http://invalid.example.net"  # NOSONAR(S5332) Rejected by the local input validator.
    enter(monkeypatch, ["not-a-url", f"{origin}/", invalid,
                        "https://sso.example.net/saaslogin1/oauth2/", "test", "staff", "", ""], secret)
    login(tmp_path, "configure-login")
    return secret


@pytest.mark.parametrize("action", ["up", "configure-login"])
def test_missing_connection_blocks_unattended_installs_before_docker(tmp_path, monkeypatch, action):
    monkeypatch.setenv(employee.MODE, "oauth2")
    monkeypatch.setattr(start, "docker_path", Mock(side_effect=AssertionError))
    monkeypatch.setattr(sys, "argv", ["start.py", str(tmp_path), action])
    with pytest.raises(ValueError, match="configure-login"):
        start.main()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("origin", [
    "http://desk.example.net:9000",  # NOSONAR(S5332) Synthetic HTTP workbench for offline configuration tests.
    "https://desk.example.net",
])
def test_default_choice_generates_callback_and_uses_enterprise_employee_id(tmp_path, monkeypatch, capsys, origin):
    secret = enterprise_config(tmp_path, monkeypatch, origin)
    printed = capsys.readouterr().err
    assert secret not in printed
    path = tmp_path / "federation/connections.json"
    assert secret in path.read_text(encoding="utf-8")
    assert not (tmp_path / "enterprise/demo").exists()
    entry = employee.preflight(tmp_path)
    assert entry["subject_field"] == "uuid"
    assert entry["subject_prefix"] == "uuid~"
    assert entry["user_id_strategy"] == "external_subject"
    assert entry["organization_id"] == "staff"
    assert os.environ["KBS_ALLOWED_HOSTS"].split(",")[-1] == "desk.example.net"
    assert entry["handoff_access_token"] is False
    assert entry["redirect_uri"] == f"{origin}/idp/v1/auth/federation/staff/callback"
    assert entry["redirect_uri"] in printed
    for field, part in (("authorization", "authorize"), ("token", "accesstoken"), ("userinfo", "userinfo")):
        assert entry[f"{field}_endpoint"] == f"{entry['issuer']}/{part}"
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    # Existing configuration requires no prompts. Loss is not a new installation.
    enter(monkeypatch, [])
    login(tmp_path)
    path.unlink()
    with pytest.raises(ValueError, match="connections.json"):
        login(tmp_path)
    assert not path.exists() and not (tmp_path / "enterprise/demo").exists()


@pytest.mark.parametrize("enabled", [False, True])
def test_enterprise_explicit_handoff_survives_rerun(tmp_path, monkeypatch, enabled):
    enterprise_config(tmp_path, monkeypatch)
    path = tmp_path / "federation/connections.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["connections"][0]["handoff_access_token"] = enabled
    path.write_text(json.dumps(config), encoding="utf-8")
    enter(monkeypatch, [])
    login(tmp_path)
    assert employee.preflight(tmp_path)["handoff_access_token"] is enabled


def test_demo_requires_opt_in_and_reuses_private_files(tmp_path, monkeypatch):
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    enter(monkeypatch, [])
    login(tmp_path)
    directory = tmp_path / "enterprise/demo"
    files = {p.name: p.read_bytes() for p in directory.iterdir()}
    assert set(files) == {"connections.json", "pw-owner", "pw-reader"}
    assert files["pw-owner"] != files["pw-reader"]
    entry = employee.preflight(tmp_path)
    assert (entry["subject_field"], entry["subject_prefix"]) == ("uuid", "uuid~")
    if os.name != "nt":
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in directory.iterdir())
    os.environ.pop(employee.MODE)
    enter(monkeypatch, ["", "", ""], key="")
    login(tmp_path)
    assert employee.demonstration()
    assert files == {p.name: p.read_bytes() for p in directory.iterdir()}
    first_install.prepare(tmp_path)
    model = first_install.values(tmp_path / "secrets.env")
    assert model["KBS_LLM_BASE_URL"] == first_install.DEMO_OFFLINE
    assert model["DA_KB_CHAT_MODEL"] == "login-only"
    assert "USER_PASSWORD" in first_install.values(tmp_path / "enterprise/enterprise.env")
    assert entry["organization_id"] == "workswarm"
    (directory / "pw-owner").unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        login(tmp_path)
    assert not (directory / "pw-owner").exists()


def test_explicit_demo_mapping_is_not_silently_switched(tmp_path, monkeypatch):
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    login(tmp_path)
    path = employee.directory(tmp_path) / "connections.json"
    config = json.loads(path.read_text())
    entry = config["connections"][0]
    entry["subject_field"] = "globalUserID"
    entry.pop("subject_prefix")
    path.write_text(json.dumps(config))
    login(tmp_path)
    assert employee.preflight(tmp_path) == entry
    entry["subject_field"] = "uuid"
    entry["subject_prefix"] = "uuid~"
    path.write_text(json.dumps(config))
    login(tmp_path)
    assert employee.preflight(tmp_path) == entry


def test_demo_allows_handoff_changes_only_with_local_directory(tmp_path, monkeypatch):
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    login(tmp_path)
    path = employee.directory(tmp_path) / "connections.json"
    config = json.loads(path.read_text())
    entry = config["connections"][0]
    assert entry["handoff_access_token"] is False
    for flag in (False, True):
        entry["handoff_access_token"] = flag
        path.write_text(json.dumps(config))
        login(tmp_path)
        assert employee.preflight(tmp_path)["handoff_access_token"] is flag
    for change in ({"handoff_access_token": "false"}, {"handoff_access_token": 1},
                   {"subject_field": "globalUserID"}, {"subject_prefix": "custom~"},
                   {"userinfo_endpoint": "https://directory.example.org/userinfo"}):
        path.write_text(json.dumps({"connections": [entry | change]}))
        with pytest.raises(ValueError, match="模拟认证配置"):
            login(tmp_path)


@pytest.mark.parametrize("args,enabled", [
    ([], False), (["--handoff-access-token"], True), (["--no-handoff-access-token"], False),
])
def test_demo_cli_handoff_default_and_overrides(tmp_path, monkeypatch, args, enabled):
    monkeypatch.setattr(sys, "argv", ["demo_idp.py", "init", "--directory", str(tmp_path), "--intranet", *args])
    employee.demo_idp.main()
    config = json.loads((tmp_path / "connections.json").read_text(encoding="utf-8"))
    assert config["connections"][0]["handoff_access_token"] is enabled
    assert employee.demo_idp.matches_demo(config, 49100, 49012, intranet_profile=True)


def test_demo_does_not_fill_partial_or_real_model_settings(tmp_path, monkeypatch):
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://model.example.net/v1")
    with pytest.raises(ValueError, match="KBS_LLM_API_KEY"):
        first_install.prepare(tmp_path)
    assert not (tmp_path / "secrets.env").exists()


def test_mixing_demo_and_production_stops_before_writing(tmp_path, monkeypatch):
    path = tmp_path / "federation/connections.json"
    path.parent.mkdir()
    path.write_text("{}")
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    with pytest.raises(ValueError, match="KBS_SECRETS_DIR"):
        login(tmp_path)
    assert not (tmp_path / "enterprise").exists()
    assert path.read_text() == "{}"


def test_mode_and_manager_binding_are_immutable(tmp_path, monkeypatch):
    enterprise_config(tmp_path, monkeypatch)
    login(tmp_path)
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    with pytest.raises(ValueError, match="KBS_AUTH_MODE"):
        login(tmp_path)
    monkeypatch.setenv(employee.MODE, "oauth2")
    (tmp_path / "enterprise/manager.ready").write_text("different")
    with pytest.raises(ValueError, match="Manager"):
        login(tmp_path)


def test_simulation_switches_to_real_enterprise_login_in_place(tmp_path, monkeypatch):
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    login(tmp_path)
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "oauth2-demo"
    monkeypatch.setenv(employee.MODE, "oauth2")
    with pytest.raises(ValueError, match="connections.json"):
        login(tmp_path, "configure-login")
    enterprise_config(tmp_path, monkeypatch)
    login(tmp_path, "configure-login")
    assert (tmp_path / "federation/connections.json").is_file()
    assert employee.preflight(tmp_path)["organization_id"] == "staff"
    login(tmp_path, "up")
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "oauth2"
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    with pytest.raises(ValueError, match="KBS_AUTH_MODE"):
        login(tmp_path)


@pytest.mark.parametrize("raw", ["{}", '{"connections":[null]}', '{"connections":[{}]}', "[]", "!",
                                 '{"connections":[], "connections":[]}'])
def test_broken_configuration_never_selects_simulation(tmp_path, monkeypatch, raw):
    monkeypatch.setenv(employee.MODE, "oauth2")
    path = tmp_path / "federation/connections.json"
    path.parent.mkdir()
    path.write_text(raw)
    with pytest.raises(ValueError, match="connections.json"):
        login(tmp_path)
    assert path.read_text() == raw and not (tmp_path / "enterprise").exists()


def test_legacy_installation_keeps_its_existing_data(tmp_path):
    (tmp_path / "enterprise").mkdir()
    (tmp_path / "enterprise/weknora.ready").touch()
    login(tmp_path)
    assert employee.auth_mode() == "local"
    assert not employee.authz_enabled()


def test_existing_local_installation_cannot_switch_to_external_oauth2(tmp_path, monkeypatch):
    (tmp_path / "enterprise").mkdir()
    (tmp_path / "enterprise/prepared").touch()
    monkeypatch.setenv(employee.MODE, "oauth2")
    with pytest.raises(ValueError, match="KBS_AUTH_MODE"):
        login(tmp_path)
    assert not (tmp_path / "federation").exists()


def test_local_and_oauth2_demo_can_switch_in_place_without_touching_on_plan(tmp_path, monkeypatch):
    login(tmp_path)
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "local"
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    login(tmp_path, "plan")
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "local"
    assert not (tmp_path / "enterprise/demo").exists()
    login(tmp_path, "up")
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "oauth2-demo"
    assert (tmp_path / "enterprise/demo/connections.json").is_file()
    assert employee.preflight(tmp_path)["organization_id"] == "workswarm"
    monkeypatch.setenv(employee.MODE, "local")
    login(tmp_path, "up")
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "local"
    monkeypatch.setenv(employee.MODE, "oauth2")
    with pytest.raises(ValueError, match="KBS_AUTH_MODE"):
        login(tmp_path, "up")


def test_first_managed_organization_is_recorded_only_after_database_success(tmp_path, monkeypatch):
    enterprise_config(tmp_path, monkeypatch)
    monkeypatch.setenv(employee.AUTHZ_MODE, "on")
    (tmp_path / "enterprise").mkdir(exist_ok=True)
    database = Mock(side_effect=[subprocess.CalledProcessError(1, "psql"), None])
    monkeypatch.setattr(start.provision, "run", database)
    ready = tmp_path / "enterprise/authz.ready"
    with pytest.raises(subprocess.CalledProcessError):
        start.provision.initialize_authorization(["compose"], tmp_path)
    assert not ready.exists()
    for _ in range(2):
        start.provision.initialize_authorization(["compose"], tmp_path)
    assert database.call_count == 2 and ready.read_text().strip() == "staff"
    assert {"org=staff", "--single-transaction", "ON_ERROR_STOP=1"} <= set(database.call_args.args)
    sql = database.call_args.kwargs["data"].decode()
    assert sql.count("ON CONFLICT DO NOTHING") == 2
    assert "enterprise_tenants" in sql and "enterprise_spaces" in sql and "dap_default" in sql
    assert "enterprise_members" not in sql and "UPDATE" not in sql
    ready.write_text("other")
    with pytest.raises(ValueError, match="知识授权"):
        employee.preflight(tmp_path)


def test_seed_only_shares_the_assistant_with_configured_organization():
    admin = Mock()
    admin.call.return_value = {"group_ids": []}
    seed.grant_resources(admin, "assistant", "runtime", "group_b", local_user=False)
    assert admin.call.call_args.args[-1] == {"ids": ["group_b"]}
    assert len(admin.ensure.call_args_list) == 2
    for call in admin.ensure.call_args_list:
        assert call.args[1]["match_exprs"] == [['group_id in ("group_b")']]
        assert "user1" not in str(call)


@pytest.mark.parametrize("platform", ["linux/amd64", "linux/arm64"])
def test_platform_default_and_explicit_override_are_diagnostics(monkeypatch, platform):
    if platform != "linux/amd64":
        monkeypatch.setenv("DOCKER_DEFAULT_PLATFORM", platform)
    log = Mock()
    monkeypatch.setattr(releases, "run", Mock(return_value=Mock(stdout=b"linux/amd64\nlinux/arm64\n", returncode=0)))
    releases.report_platform("docker", {"identity": "a", "gateway": "b"}, log)
    assert log.warning.call_args.args[1:] == (platform, "gateway" if platform == "linux/amd64" else "identity")


def test_login_probe_refuses_password_page_and_wrong_redirect(tmp_path, monkeypatch):
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    entry = employee.preflight(tmp_path, create=True)
    opener = Mock()
    monkeypatch.setattr(employee, "build_opener", lambda *_: opener)

    def page(content):
        return BytesIO(content)

    def request(location):
        opener.open.side_effect = [page(b"/employee-login.js"),
                                   page(b"/idp/v1/auth/federation/employee-entry"),
                                   HTTPError("http://localhost/", 303, "", {"Location": location}, None)]
        employee.check_entry("http://localhost", entry)

    opener.open.return_value = page(b"password")
    with pytest.raises(ValueError, match="bootstrap"):
        employee.check_entry("http://localhost", entry)
    with pytest.raises(ValueError, match="redirect"):
        request("http://localhost/auth")
    query = urlencode({k: entry[k] for k in ("client_id", "redirect_uri")})
    request(entry["authorization_endpoint"] + "?" + query)
    with pytest.raises(ValueError, match="callback"):
        request(entry["authorization_endpoint"] + "?client_id=other")


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
@pytest.mark.parametrize("mode", ["oauth2-demo", "oauth2"])
def test_real_builtin_compose_routes_identity_and_knowledge(tmp_path, monkeypatch, mode):
    monkeypatch.setenv(employee.AUTHZ_MODE, "on")
    if mode == "oauth2-demo":
        monkeypatch.setenv(employee.MODE, mode)
        login(tmp_path)
    else:
        enterprise_config(tmp_path, monkeypatch)
        monkeypatch.setenv("KBS_LLM_BASE_URL", "https://model.example.net/v1")
        monkeypatch.setenv("KBS_LLM_API_KEY", secrets.token_urlsafe(24))
    first_install.prepare(tmp_path)
    groups = start.managed_groups()
    projects = [start.read_project(cmd, names) for cmd, names in zip(start.projects(tmp_path), groups)]
    app, kb = projects
    start.check_networks(app, kb)
    start.check_authorization(app, kb, ("dap", "weknora"))
    assert "authz-migrate" in kb["services"] and "authz-migrate" not in groups[1]
    assert set(start.AUTHORIZATION) <= set(groups[1])
    assert "ojw-knora" not in groups[1]
    assert {"dap-knowledge", "weknora-app"} <= set(groups[1])
    assert (employee.DEMO_SERVICE in groups[0]) == (mode == "oauth2-demo")
    assert (employee.DEMO_SERVICE in app["services"]) == (mode == "oauth2-demo")
    identity = app["services"]["identity"]
    assert app["services"]["gateway"]["environment"]["EXTENSION_DIRS"] == "/opt/enterprise-plugins"
    assert not app["services"]["manager-web"].get("configs")
    if mode == "oauth2-demo":
        assert identity["environment"].get("IDENTITY_FEDERATION_ONLY") != "true"
        assert identity["environment"]["IDENTITY_SEED_USER1"] == "true"
        assert identity["environment"]["IDENTITY_USER1_PASSWORD"]
        assert identity["ports"][0]["host_ip"] == "127.0.0.1"
        assert app["services"][employee.DEMO_SERVICE]["network_mode"] == "service:identity"
        assert "employee_login_script" not in app.get("configs", {})
    else:
        assert identity["environment"]["IDENTITY_FEDERATION_ONLY"] == "true"
        assert identity["environment"]["IDENTITY_SEED_USER1"] == "false"
        assert "USER_PASSWORD" not in identity["environment"]
        assert not identity.get("ports")
        assert "employee_login_script" in app["configs"]
    target = app["services"]["manager-web"]["environment"]["MANAGER_WEB_AUTHZ_ADMIN_TARGET"]
    assert target == "http://authz-admin:8080"  # NOSONAR(S5332) Rendered Compose-internal upstream, no request.
    assert kb["services"]["kb-gateway"]["environment"]["KBGW_AUTHZ_MODE"] == "enforce"
    backend_ids = [item["id"] for item in json.loads(kb["configs"]["enterprise-backends"]["content"])["backends"]]
    assert backend_ids == ["dap", "weknora"]


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
@pytest.mark.parametrize("mode", ["local", "oauth2", "oauth2-demo"])
@pytest.mark.parametrize("authz", [None, "off", "on"])
def test_first_start_renders_and_orders_the_complete_employee_stack(tmp_path, monkeypatch, mode, authz):
    """Run the real first-install planner and Compose renderer without starting containers."""
    if authz is not None:
        monkeypatch.setenv(employee.AUTHZ_MODE, authz)
    authz = authz or "on"
    if mode in ("oauth2", "local"):
        if mode == "oauth2":
            enterprise_config(tmp_path, monkeypatch)
        monkeypatch.setenv("KBS_LLM_BASE_URL", "https://model.example.net/v1")
        monkeypatch.setenv("KBS_LLM_API_KEY", secrets.token_urlsafe(24))
    else:
        monkeypatch.setenv(employee.MODE, mode)
        login(tmp_path)
    first_install.prepare(tmp_path)
    app, kb = start.projects(tmp_path)
    directory = tmp_path / "enterprise/releases/test"
    directory.mkdir(parents=True)
    spec = directory / "knowledge-service.json"
    spec.write_text("{}")
    groups = start.managed_groups()
    release = {"images": {name: "synthetic" for group in groups for name in group},
               "ids": {name: "sha256:" + "0" * 64 for group in groups for name in group},
               "backends": ["dap", "weknora"] if authz == "on" else []}
    steps = []
    if mode == "oauth2":
        # Include the default private gallery overlay in this rendering.
        release["skillhub_port"] = 9002
        app = start.skillhub.connect(app, tmp_path / "enterprise/skillhub", 9002, False)
    render = start.run

    def command(*args, **kwargs):
        if args[-3:] == ("config", "--format", "json"):
            return render(*args, **kwargs)
        if args[1:3] == ("volume", "ls"):
            return subprocess.CompletedProcess(args, 0, stdout=b"")
        if args[-4:] == ("run", "--rm", "--no-deps", "authz-migrate"):
            steps.append("authz-migrate")
            return subprocess.CompletedProcess(args, 0, stdout=b"")
        if args[-11:-3] == ("run", "--rm", "--no-deps", "--pull", "never", "-T", "--entrypoint", "sh"):
            assert args[-2] == "-c" and "enterprise-migrate-plugins.py --check-only" in args[-1]
            steps.append(f"seed_plugins:{args[-3]}")
            return subprocess.CompletedProcess(args, 0, stdout=b"")
        raise AssertionError("unexpected container command")

    def up(project, services, timeout, **kwargs):
        steps.extend(services)

    monkeypatch.setattr(start, "run", command)
    monkeypatch.setattr(start, "run_up", up)
    monkeypatch.setattr(start, "check_http", lambda *a, **kw: ("http://localhost", "http://localhost"))
    monkeypatch.setattr(start, "ensure_default", Mock())
    monkeypatch.setattr(start, "verify_running", Mock())
    monkeypatch.setattr(releases, "verify", Mock())
    monkeypatch.setattr(start.skillhub, "prepare", Mock())
    for module, name in ((start, "check_ports"), (start, "check_knowledge"), (start.provision, "configure_dap"),
                         (start.provision, "configure_weknora"),
                         (start.provision, "initialize_manager"), (start.provision, "initialize_authorization"),
                         (start.provision, "connect_hub_sources"), (start.provision, "verify_first_access"),
                         (start.provision, "ensure_manual")):
        monkeypatch.setattr(module, name, lambda *a, _step=name, **kw: steps.append(_step))
    platform, knowledge = releases.first_start(start, tmp_path, (app, kb), directory, release, spec)
    expected = (["employee-idp"] if mode == "oauth2-demo" else []) + list(start.PLATFORM[:5])
    if authz == "on":
        expected += ["authz-postgres", "authz-migrate", "openfga", "authz", "authz-admin"]
        expected += ["weknora-postgres", "weknora-redis", "weknora-docreader", "weknora-app",
                     "configure_weknora", "weknora-adapter"]
    expected += ["manager-web", "dap-postgres", "configure_dap"]
    if authz == "off":
        expected += ["weknora-postgres", "weknora-redis", "weknora-docreader", "weknora-app", "configure_weknora"]
    expected += list(start.stores_for(("dap", "weknora") if authz == "on" else ()))
    expected += list(start.ENGINES) + ["seed_plugins:agentserver", "seed_plugins:gateway"]
    expected += list(start.PLATFORM[6:]) + ["check_ports"]
    if authz == "on":
        expected += ["check_knowledge"]
    expected += ["initialize_manager"]
    if authz == "on":
        expected += ["initialize_authorization"]
    expected += ["connect_hub_sources", "verify_first_access", "ensure_manual"]
    assert steps == expected
    if authz == "on":
        assert knowledge["services"]["kb-gateway"]["environment"]["KBGW_AUTHZ_MODE"] == "enforce"
    if mode == "oauth2":
        assert {"knowledge", "skillhub"} <= set(platform["services"]["gateway"]["networks"])
        assert "employee_login_script" in platform["configs"]


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_explicit_customer_settings_override_enterprise_defaults(tmp_path, monkeypatch, mode):
    monkeypatch.setenv(employee.AUTHZ_MODE, "on")
    monkeypatch.setenv("KBS_ALLOWED_HOSTS", "proxy.example.net")
    enterprise_config(tmp_path, monkeypatch)
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://model.example.net/v1")
    monkeypatch.setenv("KBS_LLM_API_KEY", secrets.token_urlsafe(24))
    monkeypatch.setenv("IDENTITY_FEDERATION_ONLY", "false")
    (tmp_path / "deploy.env").write_text(f"KBGW_AUTHZ_MODE={mode}\n")
    login(tmp_path)
    first_install.prepare(tmp_path)
    app, kb = [start.read_project(cmd, names) for cmd, names in zip(start.projects(tmp_path), start.managed_groups())]
    start.check_authorization(app, kb, ("dap", "weknora"))
    assert kb["services"]["kb-gateway"]["environment"]["KBGW_AUTHZ_MODE"] == mode
    assert "employee_login_script" not in app.get("configs", {})
    assert "IDENTITY_FEDERATION_CONFIG_FILE" in app["services"]["identity"]["environment"]
    hosts = app["services"]["gateway"]["environment"]["AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS"]
    assert hosts == "proxy.example.net,desk.example.net"
    assert employee.DEMO_SERVICE not in app["services"]


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
def test_snapshot_can_be_read_again_and_keeps_private_connection(tmp_path, monkeypatch):
    monkeypatch.setenv(employee.AUTHZ_MODE, "on")
    monkeypatch.setenv(employee.MODE, "oauth2-demo")
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://model.example.net/v1")
    monkeypatch.setenv("KBS_LLM_API_KEY", secrets.token_urlsafe(16) + "$synthetic")
    login(tmp_path)
    first_install.prepare(tmp_path)
    groups = start.managed_groups()
    configs = [start.read_project(cmd, names) for cmd, names in zip(start.projects(tmp_path), groups)]
    record = {"version": "stage", "projects": [c["name"] for c in configs],
              "ids": {name: "sha256:" + "0" * 64 for group in groups for name in group}}
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    spec = tmp_path / "knowledge-service.json"
    spec.write_text("{}")
    releases.snapshot(stage, configs, groups, record, spec)
    commands = releases.release_commands(start, tmp_path, record)
    app, kb = [start.read_project(cmd, names) for cmd, names in zip(commands, groups)]
    start.check_networks(app, kb)
    start.check_authorization(app, kb, ("dap", "weknora"))
    assert kb["services"]["authz-migrate"]["image"] == kb["services"]["openfga"]["image"]
    assert kb["services"]["da-engine"]["entrypoint"] == configs[1]["services"]["da-engine"]["entrypoint"]
    assert app["services"]["web-server"]["environment"] == configs[0]["services"]["web-server"]["environment"]
    identity = app["services"]["identity"]
    mount = next(m for m in identity["volumes"] if m["target"] == "/run/enterprise-federation")
    assert mount["read_only"] and Path(mount["source"]).is_relative_to(stage)
    assert employee.read_connection(Path(mount["source"])) == employee.preflight(tmp_path)
    assert app["services"][employee.DEMO_SERVICE]["network_mode"] == "service:identity"


def test_manager_reload_after_address_change_is_bounded(monkeypatch):
    def page(status=200, body=b""):
        value = BytesIO(body)
        value.status = status
        return value

    opener = Mock()
    monkeypatch.setattr(start, "build_opener", lambda *_: opener)
    monkeypatch.setattr(start.time, "sleep", Mock())
    for ready in (True, False):
        refresh = Mock()
        title = "知识权限管理" if ready else "Manager"
        opener.open.side_effect = [page(), page(), page(401), page(404),
                                   page(200, f"<title>{title}</title>".encode())]
        if ready:
            start.wait_http("http://localhost", "http://localhost:15200", 4,
                            authorized=True, refresh_manager=refresh)
        else:
            with pytest.raises(ValueError, match="template mount"):
                start.wait_http("http://localhost", "http://localhost:15200", 4,
                                authorized=True, refresh_manager=refresh)
        refresh.assert_called_once_with()


@pytest.mark.parametrize("failure", ["plugin", "shadow", "offline", "recover"])
def test_knowledge_readiness_waits_for_adapter_and_accepts_custom_mode(monkeypatch, failure):
    import urllib.request

    def body(data):
        return BytesIO(json.dumps(data).encode())

    opener = Mock()
    plugin = {"plugin_id": "kb-manager", "entry_url": "/kb", "enabled": failure != "plugin"}
    mode = "shadow" if failure == "shadow" else "enforce"
    health = {"authz_mode": mode, "backends": {"dap": "unavailable"}}
    opener.open.side_effect = [body({"plugins": [plugin]}), body(health),
                               body({"authz_mode": mode, "backends": {"dap": "ok"}})]
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: opener)
    monkeypatch.setattr(start.time, "sleep", Mock())
    monkeypatch.setattr(sys, "argv", ["check", "19000", "10" if failure in ("recover", "shadow") else "0", mode, "dap"])
    if failure in ("recover", "shadow"):
        exec(start.CHECK_KNOWLEDGE, {})
        assert opener.open.call_count == 3
    else:
        messages = {"plugin": "kb-manager", "offline": "not ready: dap"}
        expected = messages.get(failure, "")
        with pytest.raises(BaseException, match=expected) as caught:
            exec(start.CHECK_KNOWLEDGE, {})
        assert caught.type.__name__ == "SystemExit"


@pytest.mark.parametrize("mode", ["local", "oauth2", "oauth2-demo"])
@pytest.mark.parametrize("authz", [None, "off", "on"])
def test_independent_modes_render_and_preserve_desktop(tmp_path, monkeypatch, mode, authz):
    """Synthetic settings exercise real Compose interpolation without starting services."""
    if authz is not None:
        monkeypatch.setenv(employee.AUTHZ_MODE, authz)
    authz = authz or "on"
    monkeypatch.setenv(employee.MODE, mode)
    if mode == "oauth2":
        enterprise_config(tmp_path, monkeypatch)
    login(tmp_path)
    assert (tmp_path / "enterprise/knowledge-mode").read_text().strip() == authz
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://model.example.net/v1")
    monkeypatch.setenv("KBS_LLM_API_KEY", secrets.token_urlsafe(24))
    first_install.prepare(tmp_path)
    first_install.prepare(tmp_path)
    fields = first_install.values(tmp_path / "enterprise/enterprise.env")
    assert ("USER_PASSWORD" in fields) == (mode != "oauth2")
    assert (tmp_path / "weknora.env").exists()
    assert (tmp_path / "enterprise-authz.env").exists() == (authz == "on")
    keys = first_install.values(tmp_path / "gateway.env")
    assert len(keys) == (2 if authz == "on" else 3)
    if not shutil.which("docker"):
        pytest.skip("Docker Compose is required for offline rendering")
    app, kb = start.projects(tmp_path)
    groups = start.managed_groups()
    platform, knowledge = [start.read_project(cmd, names) for cmd, names in zip((app, kb), groups, strict=True)]
    start.check_networks(platform, knowledge)
    assert ("authz" in knowledge["services"]) == (authz == "on")
    assert "weknora-app" in knowledge["services"]
    assert ("ojw-knora" in knowledge["services"]) == (authz == "off")
    identity = platform["services"]["identity"]["environment"]
    assert ("IDENTITY_FEDERATION_CONFIG_FILE" in identity) == (mode != "local")
    if authz == "on":
        start.check_authorization(platform, knowledge, ("dap", "weknora"))
    assert platform["services"]["manager"]["image"].startswith("workswarm-enterprise/management:")
    assert platform["services"]["manager-web"]["image"].endswith(":local")
    if mode == "local":
        assert not (tmp_path / "enterprise/demo").exists()
    # Existing desktop overlay remains in the command for every combination.
    overlay = tmp_path / "desktop-https/compose.https.json"
    overlay.parent.mkdir()
    overlay.write_text('{"services":{"desktop-https":{"image":"nginx:alpine"}}}')
    desktop_app, _ = start.projects(tmp_path)
    assert str(overlay) in desktop_app
    platform["services"]["desktop-https"] = {}
    assert "desktop-https" in start.managed_groups(platform)[0]


@pytest.mark.parametrize("marker", ["prepared", "projects.json", "releases/history.json", "weknora.ready"])
@pytest.mark.parametrize("mode", [None, "local", "oauth2", "oauth2-demo"])
def test_legacy_local_installation_is_compatible_and_only_blocks_external_oauth2(tmp_path, monkeypatch, marker, mode):
    path = tmp_path / "enterprise" / marker
    path.parent.mkdir(parents=True)
    path.touch()
    if mode:
        monkeypatch.setenv(employee.MODE, mode)
    if mode == "oauth2":
        with pytest.raises(ValueError, match="KBS_SECRETS_DIR"):
            login(tmp_path)
    elif mode == "oauth2-demo":
        login(tmp_path)
        assert employee.auth_mode() == "oauth2-demo"
        assert (tmp_path / "enterprise/demo/connections.json").is_file()
    else:
        login(tmp_path)
        assert employee.auth_mode() == "local"
        assert (path.parent / "demo").exists() is False


@pytest.mark.parametrize("saved", ["off", "on", "legacy", "authz"])
def test_knowledge_lock_reused_and_conflicting_switch_refused(tmp_path, monkeypatch, saved):
    base = tmp_path / "enterprise"
    base.mkdir()
    (base / "knowledge-mode").write_text(saved)
    login(tmp_path, "plan")
    enabled = saved in ("on", "authz")
    assert employee.authz_enabled() is enabled
    monkeypatch.setenv(employee.AUTHZ_MODE, "off" if enabled else "on")
    with pytest.raises(ValueError, match="KBS_KNOWLEDGE_AUTHZ"):
        login(tmp_path)
    assert (base / "knowledge-mode").read_text() == saved
    assert not (base / "login-mode").exists()


@pytest.mark.parametrize("mode", ["local", "oauth2-demo"])
def test_plan_never_creates_settings(tmp_path, monkeypatch, mode):
    settings = tmp_path / "new"
    monkeypatch.setenv(employee.MODE, mode)
    monkeypatch.setattr(start, "docker_path", Mock(side_effect=AssertionError))
    login(settings, "plan")
    releases.deploy(start, settings, "plan")
    assert not settings.exists()


def test_configure_login_refuses_local_lock_without_changing_it(tmp_path):
    login(tmp_path)
    os.environ.pop(employee.MODE)
    with pytest.raises(ValueError, match="KBS_AUTH_MODE"):
        login(tmp_path, "configure-login")
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "local"
    assert not (tmp_path / "federation").exists()


def test_legacy_authz_ready_is_respected(tmp_path, monkeypatch):
    base = tmp_path / "enterprise"
    base.mkdir()
    (base / "authz.ready").write_text("workswarm")
    login(tmp_path, "plan")
    assert employee.authz_enabled()
    assert employee.knowledge_backends() == ("dap",)
    monkeypatch.setenv(employee.AUTHZ_MODE, "off")
    with pytest.raises(ValueError, match="KBS_KNOWLEDGE_AUTHZ"):
        login(tmp_path)


@pytest.mark.parametrize("authz", ["off", "on"])
def test_local_authorization_uses_workswarm_without_federation(tmp_path, monkeypatch, authz):
    monkeypatch.setenv(employee.AUTHZ_MODE, authz)
    login(tmp_path)
    monkeypatch.setattr(employee, "preflight", Mock(side_effect=AssertionError))
    database = Mock()
    monkeypatch.setattr(start.provision, "run", database)
    start.provision.initialize_authorization(["compose"], tmp_path)
    if authz == "on":
        assert "org=workswarm" in database.call_args.args
        assert (tmp_path / "enterprise/authz.ready").read_text().strip() == "workswarm"
    else:
        database.assert_not_called()
        assert not (tmp_path / "enterprise/authz.ready").exists()


def test_oauth_first_access_checks_redirect_without_password(tmp_path, monkeypatch):
    enterprise_config(tmp_path, monkeypatch)
    login(tmp_path)
    probe = Mock()
    monkeypatch.setattr(employee, "check_entry", probe)
    monkeypatch.setattr(start.provision, "build_opener", Mock(side_effect=AssertionError))
    start.provision.verify_first_access(tmp_path, "http://localhost", 10)
    probe.assert_called_once()
    assert (tmp_path / "enterprise/access.ready").exists()


def test_local_seed_keeps_user_and_org_grants():
    admin = Mock()
    admin.call.return_value = {"group_ids": [], "user_ids": []}
    seed.grant_resources(admin, "assistant", "runtime", local_user=True)
    assert any(call.args[-1] == {"ids": ["admin", "user1"]} for call in admin.call.call_args_list)
    for call in admin.ensure.call_args_list:
        assert call.args[1]["match_exprs"] == [['user_id in ("user1", "admin")', 'group_id in ("workswarm")']]


@pytest.mark.parametrize("filename", ["login-mode", "knowledge-mode"])
def test_corrupt_mode_lock_is_not_silently_replaced(tmp_path, filename):
    base = tmp_path / "enterprise"
    base.mkdir()
    (base / filename).write_text("")
    with pytest.raises(ValueError, match="锁文件"):
        login(tmp_path)
    assert (base / filename).read_text() == ""


@pytest.mark.parametrize("marker", ["prepared", "projects.json", "releases/history.json", "weknora.ready"])
@pytest.mark.parametrize("requested", [None, "off", "on"])
def test_old_knowledge_stack_is_retained_after_default_change(tmp_path, monkeypatch, marker, requested):
    path = tmp_path / "enterprise" / marker
    path.parent.mkdir(parents=True)
    path.touch()
    if requested is not None:
        monkeypatch.setenv(employee.AUTHZ_MODE, requested)
    if requested == "on":
        with pytest.raises(ValueError, match="KBS_KNOWLEDGE_AUTHZ"):
            login(tmp_path)
        assert not (tmp_path / "enterprise/knowledge-mode").exists()
    else:
        login(tmp_path, "plan")
        assert not employee.authz_enabled()
        assert not (tmp_path / "enterprise/knowledge-mode").exists()
        login(tmp_path)
        assert (tmp_path / "enterprise/knowledge-mode").read_text().strip() == "off"
        assert start.options_for(tmp_path) == {}


def test_switch_between_local_and_oauth2_demo_tracks_demo_service_and_identity(tmp_path, monkeypatch):
    local = {"version": "v1", "images": {"identity": "mgmt:1"}}
    demo = {"version": "v2", "images": {"identity": "mgmt:1", employee.DEMO_SERVICE: "mgmt:1"}}
    activation = Mock()
    monkeypatch.setattr(releases, "activate", activation)
    releases.switch(start, tmp_path, local, demo, set())
    assert activation.call_args.args[2] == demo
    assert activation.call_args.args[3] == {employee.DEMO_SERVICE, "identity"}
    activation.reset_mock()
    releases.switch(start, tmp_path, demo, local, set())
    assert activation.call_args.args[2] == local
    assert activation.call_args.args[3] == {employee.DEMO_SERVICE, "identity"}


def test_demo_idp_login_page_links_back_to_swarm_native_login():
    config = employee.demo_idp.connections(15198, 15199, intranet_profile=True, organization_id="workswarm")
    assert config["connections"][0]["organization_id"] == "workswarm"
    assert employee.demo_idp.matches_demo(config, 15198, 15199, intranet_profile=True)
    passwords = {name: secrets.token_urlsafe(24) for name in employee.demo_idp.PEOPLE}
    app = employee.demo_idp.create_app(config, passwords, intranet_profile=True)
    assert not any(route.path.startswith("/oidc") for route in app.routes)
    client = config["connections"][0]
    from fastapi.testclient import TestClient
    with TestClient(app, base_url="http://127.0.0.1:15198") as http:
        response = http.get(
            f"{employee.demo_idp.BASE}/authorize",
            params={
                "response_type": "code",
                "state": "demo-state",
                "scope": client["scope"],
                "client_id": client["client_id"],
                "redirect_uri": client["redirect_uri"],
                "display": client["display"],
            },
        )
        invalid_password = secrets.token_urlsafe(24)
        rejected = http.post(response.request.url, data={"username": "operator_a", "password": invalid_password})
    assert rejected.status_code == 401
    assert "企业账号或密码有误" in rejected.text
    assert invalid_password not in rejected.text
    for page in (response, rejected):
        assert '<form method="post">' in page.text
        assert 'name="username"' in page.text and 'name="password"' in page.text
        assert "或使用Swarm原生账号" in page.text
        assert "<!--BLUEPRINT-->" not in page.text and "/*LOGIN_THEME*/" not in page.text
    assert response.status_code == 200
    assert 'href="http://127.0.0.1:15199/auth"' in response.text
    assert "使用 Swarm 原生账号登录" in response.text


def test_fresh_default_locks_local_and_authorization_without_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(employee, "_wizard", Mock(side_effect=AssertionError))
    assert employee.authz_enabled()
    login(tmp_path, "plan")
    assert not list(tmp_path.iterdir())
    login(tmp_path)
    assert employee.auth_mode() == "local"
    assert employee.authz_enabled()
    assert (tmp_path / "enterprise/login-mode").read_text().strip() == "local"
    assert (tmp_path / "enterprise/knowledge-mode").read_text().strip() == "on"
    assert (tmp_path / "enterprise/backends-mode").read_text().strip() == "dap,weknora"
    assert start.options_for(tmp_path) == {"knowledge_backends": ("dap", "weknora")}
    monkeypatch.setenv(employee.AUTHZ_MODE, "off")
    with pytest.raises(ValueError, match="KBS_KNOWLEDGE_AUTHZ"):
        login(tmp_path)
