"""Integration-level startup checks with synthetic Docker responses and files."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "swarm/enterprise/start.py"
spec = importlib.util.spec_from_file_location("workswarm_start", SCRIPT)
launcher = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    spec.loader.exec_module(launcher)


@pytest.mark.parametrize("count", ["1", "2"])
def test_agent_readiness_checks_every_instance(count, monkeypatch):
    settings = {"KBS_AGENTSERVER_INSTANCES": count}
    platform = {"services": {
        "agentserver": {"environment": {**settings, "AGENT_HTTP_PORT": "8766"}},
        "gateway": {"environment": {**settings, "WEB_PORT": "19000"}},
    }}
    command = Mock()
    monkeypatch.setattr(launcher, "run", command)
    launcher.check_ports(["compose"], platform, 15)
    args = command.call_args.args
    with patch.object(sys, "argv", ["probe", *args[-4:]]), patch("socket.create_connection") as connect:
        exec(args[-5], {})
    expected = [("agentserver", 8766)]
    if count == "2":
        expected.append(("agentserver", 8767))
    assert [call.args[0] for call in connect.call_args_list] == [*expected, ("gateway", 19000)]


@pytest.mark.parametrize("counts", [("2", "1"), ("1", "2"), ("3", "3")])
def test_invalid_agent_topology_stops_before_deployment(counts):
    services = {name: {"environment": {"KBS_AGENTSERVER_INSTANCES": value}}
                for name, value in zip(("agentserver", "gateway"), counts)}
    with pytest.raises(ValueError, match="KBS_AGENTSERVER_INSTANCES"):
        launcher.check_networks({"services": services}, {})


def test_non_absolute_program_is_refused():
    with pytest.raises(ValueError, match="absolute path"):
        launcher.run("docker", "version")


def test_bundle_selects_both_projects_and_uses_shipped_overlays(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "compose_command", lambda: ["docker", "compose"])
    deploy = tmp_path / "example" / "deploy"
    deploy.mkdir(parents=True)
    for name in ("enterprise.env", "compose.yaml"):
        (deploy / name).touch()
    for name in ("keys.env", "secrets.env", "gateway.env", "weknora.env", "da-platform.env"):
        (tmp_path / name).touch()
    (tmp_path / "enterprise-start.json").write_text(json.dumps({"bundle": "example"}))
    app, kb = launcher.projects(tmp_path)
    assert str(deploy / "compose.yaml") in app
    assert str(SCRIPT.parent / "compose.integration.yaml") in app
    assert str(SCRIPT.parent / "compose.knowledge.yaml") in kb
    assert {"ojw", "da-platform", "weknora"}.issubset(kb)


def test_status_and_plan_never_rotate_certificates(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "compose_command", lambda: ["docker", "compose"])
    deploy = tmp_path / "enterprise" / "deploy"
    deploy.mkdir(parents=True)
    (deploy / "compose.yaml").touch()
    (deploy / "enterprise.env").write_text("IDENTITY_DESKTOP_SERVER_ORIGIN=https://192.0.2.10\n")
    for name in ("keys.env", "secrets.env", "gateway.env", "weknora.env", "da-platform.env"):
        (tmp_path / name).touch()
    state = tmp_path / "desktop-https"
    for action in ("plan", "status", "logs", "restart", "stop"):
        launcher.projects(tmp_path, action=action)
        assert not state.exists()
    state.mkdir()
    overlay = state / "compose.https.json"
    overlay.write_text('{"services":{}}')
    ports_overlay = state / "compose.desktop-ports.yaml"
    ports_overlay.write_text("services:\n  user-web:\n    ports: !reset []\n")
    for action in ("plan", "status"):
        app, _ = launcher.projects(tmp_path, action=action)
        assert Path(app[-1]) == overlay
        assert Path(app[-3]) == ports_overlay
    assert overlay.read_text() == '{"services":{}}'
    # Clearing IDENTITY_DESKTOP_SERVER_ORIGIN removes stale overlays on up
    (deploy / "enterprise.env").write_text("")
    app, _ = launcher.projects(tmp_path, action="up")
    assert not overlay.exists() and not ports_overlay.exists()
    assert str(overlay) not in app


def config(services, project, alias, remote):
    images = {name: {"image": f"example/{name}:pinned"} for name in services}
    return {"name": project, "services": images, "networks": {
        "default": {"name": project}, alias: {"name": remote, "external": True}}}


@pytest.fixture
def setup(monkeypatch):
    app = config(launcher.PLATFORM, "platform", "knowledge", "store")
    kb = config(launcher.KNOWLEDGE, "store", "enterprise", "platform")
    for name, port in (("user-web", "8001"), ("manager-web", "8002")):
        app["services"][name]["ports"] = [{"published": port}]
    app["services"]["agentserver"]["environment"] = {"AGENT_HTTP_PORT": "8003"}
    app["services"]["gateway"]["environment"] = {"WEB_PORT": "8004"}
    calls = []

    def runner(*args, **kwargs):
        calls.append(args)
        if "config" in args:
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(app if "app" in args else kb))
        if "ps" in args:
            return subprocess.CompletedProcess(args, 0, stdout=(args[-1] + "\n").encode())
        if "inspect" in args and "{{.Image}}" in args:
            ids = args[args.index("{{.Image}}") + 1:]
            return subprocess.CompletedProcess(args, 0, stdout=b"sha256:synthetic\n" * len(ids))
        return subprocess.CompletedProcess(args, int("inspect" in args), stdout=b"")

    monkeypatch.setattr(launcher, "docker_path", lambda: "docker")
    monkeypatch.setattr(launcher, "run", runner)
    monkeypatch.setattr(launcher, "wait_http", Mock())
    monkeypatch.setattr(launcher.verify_control_plane, "verify_local_images", Mock())
    monkeypatch.setattr(launcher.verify_control_plane, "verify", Mock())
    return app, kb, calls


def start(**kwargs):
    launcher.start(["compose", "-f", "app", "-f", "app-overlay"],
                   ["compose", "-f", "kb", "-f", "kb-overlay"], **kwargs)


def test_first_boot_creates_both_networks_before_cross_project_links(setup):
    _, _, calls = setup
    start()
    stages = [cmd for cmd in calls if "up" in cmd]
    assert "postgres" in stages[0] and "app-overlay" not in stages[0]
    assert "kbs-redis" in stages[1] and "kb-overlay" not in stages[1]
    assert all("--wait" in cmd and "--no-recreate" in cmd for cmd in stages)
    assert "ojw-adapter" in stages[3] and "da-engine" in stages[4]
    assert "user-web" in stages[-1]
    assert not any({"edge", "swarm"}.intersection(cmd) for cmd in stages)
    launcher.wait_http.assert_called_once()


def test_unqualified_control_plane_stops_before_startup(setup):
    _, _, calls = setup
    launcher.verify_control_plane.verify_local_images.side_effect = ValueError("image mismatch")
    with pytest.raises(ValueError, match="image mismatch"):
        start()
    assert not any("up" in command for command in calls)


def test_stale_running_control_plane_stops_before_execution(setup):
    _, _, calls = setup
    launcher.verify_control_plane.verify.side_effect = ValueError("stale container")
    with pytest.raises(ValueError, match="stale container"):
        start()
    assert not any("agentserver" in command for command in calls if "up" in command)


def test_invalid_network_fails_before_any_start(setup):
    _, kb, calls = setup
    kb["networks"]["enterprise"]["name"] = "wrong"
    with pytest.raises(ValueError, match="network"):
        start()
    assert all("config" in args for args in calls)


def test_missing_mount_fails_before_any_start(setup, tmp_path):
    _, kb, calls = setup
    kb["services"]["da-engine"]["volumes"] = [
        {"type": "bind", "source": str(tmp_path), "target": "/config/example.json"}]
    with pytest.raises(ValueError, match="Missing bind source"):
        start()
    assert all("config" in args for args in calls)


def test_only_missing_standard_images_are_planned_before_start(setup, capsys):
    _, kb, calls = setup
    kb["services"]["ojw-knora"]["image"] = "kb-suite/ojw-knora:dev"
    kb["services"]["lf-engine"]["image"] = "kb-suite/loop-forest:current"
    start(plan_only=True)
    assert capsys.readouterr().out.splitlines() == ["build-da", "build-lf", "build-ojw"]
    assert not any("up" in args for args in calls)


def test_missing_image_after_build_does_not_start_partial_stack(setup):
    _, kb, calls = setup
    kb["services"]["ojw-knora"]["image"] = "kb-suite/ojw-knora:dev"
    with pytest.raises(ValueError, match="build-ojw"):
        start()
    assert not any("up" in args for args in calls)


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    # Explicit legacy mode keeps these WeKnora initialization regressions meaningful.
    monkeypatch.setenv("KBS_KNOWLEDGE_AUTHZ", "off")
    import secrets
    monkeypatch.setenv("KBS_LLM_BASE_URL", "https://example.org/v1")
    monkeypatch.setenv("KBS_LLM_API_KEY", secrets.token_urlsafe())
    monkeypatch.setenv("DA_KB_CHAT_MODEL", "example-chat")
    launcher.first_install.prepare(tmp_path)
    return tmp_path


def test_prepare_preserves_secrets_and_refuses_lost_configuration(fresh, monkeypatch, capsys):
    first = launcher.first_install
    original = {p: p.read_bytes() for p in fresh.rglob("*") if p.is_file()}
    config = first.values(fresh / "enterprise/enterprise.env")
    assert config["ADMIN_PASSWORD"] != config["USER_PASSWORD"]
    assert first.values(fresh / "secrets.env")["DA_KB_CHAT_MODEL"] == "example-chat"
    monkeypatch.delenv("KBS_LLM_API_KEY")
    first.prepare(fresh)
    assert original == {p: p.read_bytes() for p in original}
    assert not any(capsys.readouterr())
    (fresh / "keys.env").unlink()
    with pytest.raises(ValueError, match="keys.env"):
        first.prepare(fresh)
    assert not (fresh / "keys.env").exists()


def test_new_config_refuses_existing_volume_and_checks_project_on_retry(fresh):
    verify = launcher.first_install.verify_installation
    app = {"name": "app", "volumes": {"postgres": {"name": "app_postgres"}}}
    kb = {"name": "kb", "volumes": {"dap-pg": {"name": "kb_dap-pg"}}}
    with pytest.raises(ValueError, match="Existing data"):
        verify(fresh, app, kb, {"app_postgres"}, claim=True)
    verify(fresh, app, kb, set(), claim=True)
    verify(fresh, app, kb, {"app_postgres"})
    with pytest.raises(ValueError, match="project names"):
        verify(fresh, app, dict(kb, name="other"), set())
    (fresh / "enterprise/manager.ready").touch()
    with pytest.raises(ValueError, match="database volume"):
        verify(fresh, app, kb, set())


def test_failed_weknora_retries_only_incomplete_phase(fresh, monkeypatch):
    provision = launcher.provision
    dap = Mock()
    weknora = Mock(side_effect=[ValueError("unavailable"), None])
    monkeypatch.setattr(provision, "configure_dap", dap)
    monkeypatch.setattr(provision, "configure_weknora", weknora)
    args = (["compose"], fresh, {}, Mock(), 10)
    with pytest.raises(ValueError, match="unavailable"):
        provision.initialize_knowledge(*args)
    provision.initialize_knowledge(*args)
    provision.initialize_knowledge(*args)
    dap.assert_called_once()
    assert weknora.call_count == 2


def test_native_projects_do_not_need_external_deploy_directory(fresh, monkeypatch):
    monkeypatch.setattr(launcher, "compose_command", lambda: ["docker", "compose"])
    app, kb = launcher.projects(fresh)
    assert str(SCRIPT.parent / "native/compose.yaml") in app
    assert str(fresh / "enterprise/enterprise.env") in app
    assert str(fresh / "secrets.env") in kb
    assert not (fresh / "enterprise/deploy").exists()


def test_builtin_auto_tls_does_not_need_a_deployment_address(fresh, monkeypatch):
    for key in ("IDENTITY_DESKTOP_SERVER_ORIGIN", "ENTERPRISE_TLS_MODE", "ENT_WEB_PORT", "ENT_WEB_BIND"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(launcher, "compose_command", lambda: ["docker", "compose"])
    web = {"ports": [{"published": "15199", "target": 5173, "host_ip": "127.0.0.1"}]}
    monkeypatch.setattr(launcher, "read_project", lambda *_: {"services": {"user-web": web}})
    original = (fresh / "enterprise/enterprise.env").read_bytes()
    with patch("socket.getaddrinfo", side_effect=AssertionError), patch("socket.create_connection", side_effect=AssertionError):
        launcher.projects(fresh, action="plan")
        assert not (fresh / "desktop-https").exists()
        app, _ = launcher.projects(fresh, action="up")
    assert (fresh / "enterprise/enterprise.env").read_bytes() == original
    services = json.loads(Path(app[-1]).read_text())["services"]
    identity = services["identity"]["environment"]
    assert not identity["IDENTITY_DESKTOP_SERVER_ORIGIN"]
    assert identity["IDENTITY_DESKTOP_HTTPS_PORT"] == "15199"
    assert identity["IDENTITY_DESKTOP_CA_DER"]
    assert services["desktop-https"]["ports"] == [
        {"target": 8443, "published": "15199", "host_ip": "127.0.0.1"},
    ]
    assert launcher.frontend_url({"services": services}, "user-web") == "http://127.0.0.1:15199"
    assert launcher.projects(fresh, action="plan")[0][-1] == app[-1]


def test_missing_generated_da_spec_and_management_image_are_built(setup, monkeypatch, tmp_path, capsys):
    app, kb, _ = setup
    missing = tmp_path / "generated.json"
    monkeypatch.setattr(launcher, "DA_SPEC", missing)
    kb["services"]["da-engine"]["volumes"] = [{"type": "bind", "source": str(missing), "target": "/spec.json"}]
    app["services"]["manager"]["image"] = "workswarm-enterprise/management:local"
    start(plan_only=True)
    assert capsys.readouterr().out.splitlines() == ["build-da", "build-enterprise"]


@pytest.mark.parametrize("action", ["status", "stop", "logs", "restart"])
def test_non_install_actions_do_not_generate_files(monkeypatch, tmp_path, action):
    settings = tmp_path / "missing"
    monkeypatch.setattr(sys, "argv", ["start.py", str(settings), action])
    monkeypatch.setenv("KBS_SECRETS_DIR", str(settings))
    with pytest.raises(ValueError, match="enterprise.env"):
        launcher.main()
    assert not settings.exists()


def test_low_disk_stops_before_new_installation(setup, fresh, monkeypatch):
    app, kb, calls = setup
    app["volumes"] = kb["volumes"] = {}
    app["services"]["manager"]["image"] = "workswarm-enterprise/management:local"
    monkeypatch.setenv("KBS_DOCKER_DATA_DIR", str(fresh))
    monkeypatch.setattr(launcher.shutil, "disk_usage", lambda path: Mock(free=2 ** 30))
    with pytest.raises(ValueError, match="Docker data disk"):
        start(plan_only=True, settings=fresh)
    assert not any("up" in args for args in calls)
    assert not (fresh / "enterprise/projects.json").exists()


def test_prompts_only_write_to_stderr(tmp_path, monkeypatch, capsys):
    import secrets
    first = launcher.first_install
    monkeypatch.delenv("KBS_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("KBS_LLM_API_KEY", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "https://example.org/v1")
    key = secrets.token_urlsafe()
    monkeypatch.setattr(first.getpass, "getpass", lambda prompt: key)
    first.prepare(tmp_path)
    out = capsys.readouterr()
    assert not out.out and key not in out.err
    assert out.err.count("KBS_LLM_BASE_URL") == out.err.count("KBS_LLM_API_KEY") == 1
    assert first.values(tmp_path / "secrets.env")["KBS_LLM_API_KEY"] == key


def test_clean_enterprise_plan_builds_every_missing_component_before_start(setup, fresh, monkeypatch, capsys):
    app, kb, calls = setup
    app["volumes"] = kb["volumes"] = {}
    monkeypatch.setattr(launcher, "check_storage", Mock())
    for name, image in (("da-engine", "deepanalyze-java:current"), ("lf-engine", "loop-forest:current"),
                        ("dap-knowledge", "da-platform-knowledge:current"), ("ojw-knora", "ojw-knora:dev"),
                        ("kb-gateway", "kb-gateway:dev")):
        kb["services"][name]["image"] = "kb-suite/" + image
    start(plan_only=True, settings=fresh)
    assert capsys.readouterr().out.splitlines() == [
        "build-da", "build-lf", "build-dap", "build-ojw", "build-gateway", "build-enterprise"]
    launcher.verify_control_plane.verify_local_images.assert_not_called()
    assert not any("up" in command for command in calls)
    assert not (fresh / "enterprise/projects.json").exists()


def test_staged_image_ids_keep_builtin_service_selection(setup, fresh, monkeypatch):
    app, kb, calls = setup
    app["volumes"] = kb["volumes"] = {}
    staged = dict.fromkeys(launcher.enterprise_images.SERVICES, "sha256:synthetic")
    for method in ("initialize_knowledge", "initialize_manager", "verify_first_access"):
        monkeypatch.setattr(launcher.provision, method, Mock())
    start(settings=fresh, selected=staged)
    started = set()
    for cmd in calls:
        if "up" in cmd:
            started.update(cmd)
    assert set(launcher.KNOWLEDGE).issubset(started)
    assert started.isdisjoint(launcher.AUTHORIZATION)
    launcher.provision.verify_first_access.assert_called_once()
    assert launcher.wait_http.call_args.kwargs == {"check_identity": True, "authorized": False}


def test_builtin_rejects_a_stale_running_manager_before_seeding(setup, fresh, monkeypatch):
    app, kb, calls = setup
    app["volumes"] = kb["volumes"] = {}
    expected = dict.fromkeys(launcher.enterprise_images.SERVICES, "sha256:synthetic")
    expected["manager"] = "sha256:updated"
    monkeypatch.setattr(launcher.enterprise_images, "inspect_images", Mock(return_value=expected))
    monkeypatch.setattr(launcher, "check_storage", Mock())
    with pytest.raises(ValueError, match="manager"):
        start(settings=fresh)
    assert not any("agentserver" in command for command in calls if "up" in command)
    assert not any((fresh / "enterprise").glob("*.ready"))


@pytest.mark.parametrize("issue", ["old-source", "wrong-role", "matching"])
def test_image_tags_alone_cannot_qualify_a_first_install(monkeypatch, issue):
    images = launcher.enterprise_images
    monkeypatch.setattr(images, "fingerprint", lambda role: "current")
    roles = dict.fromkeys(images.SERVICES, "execution")
    roles.update({"identity": "management", "manager": "management",
                  "manager-web": "manager-web", "user-web": "user-web"})
    services = {key: {"image": f"workswarm-enterprise/{role}:local"} for key, role in roles.items()}
    rows = []
    for role in sorted(set(roles.values())):
        labels = {images.LABEL: "current", "org.workswarm.enterprise.role": role}
        if role == "management" and issue == "old-source":
            labels[images.LABEL] = "old"
        if role == "user-web" and issue == "wrong-role":
            labels["org.workswarm.enterprise.role"] = "manager-web"
        rows.append(json.dumps("sha256:" + role) + " " + json.dumps(labels))
    inspect = Mock(return_value=subprocess.CompletedProcess([], 0, stdout="\n".join(rows).encode()))
    expected = {key: "sha256:" + role for key, role in roles.items()} if issue == "matching" else {}
    assert images.inspect_images("docker", inspect, services) == expected


def test_first_login_requires_grant_and_does_not_use_initial_password_on_restart(fresh, monkeypatch):
    from io import BytesIO
    client = Mock()
    monkeypatch.setattr(launcher.provision, "build_opener", lambda *args: client)
    login = b'{"access_token":"example","refresh_token":"example"}'
    client.open.side_effect = [BytesIO(login), BytesIO(b'{"data":{"contexts":[]}}'), BytesIO(),
                               BytesIO(login), BytesIO(b'{"data":{"contexts":[{"cluster_id":"workswarm"}]}}'),
                               BytesIO()]
    check = launcher.provision.verify_first_access
    with pytest.raises(ValueError, match="no WorkSwarm assistant"):
        check(fresh, "http://localhost", 0)
    assert not (fresh / "enterprise/access.ready").exists()
    check(fresh, "http://localhost", 0)
    assert client.open.call_args.args[0].full_url.endswith("/auth/logout")
    client.open.reset_mock()
    check(fresh, "http://localhost", 0)
    client.open.assert_not_called()


def test_manager_retry_keeps_credentials_in_their_own_phase(fresh, monkeypatch, capsys):
    import secrets
    provision = launcher.provision
    platform = {"services": {"agentserver": {"image": "example/agent:pinned"},
                             "user-web": {"environment": {"GATEWAY_URL": "https://gateway.example.org"}}}}
    model = launcher.first_install.values(fresh / "secrets.env")
    password = launcher.first_install.values(fresh / "enterprise/enterprise.env")["ADMIN_PASSWORD"]
    token = secrets.token_urlsafe()
    marker = fresh / "enterprise/manager.ready"
    phases = []

    def runner(*args, data=None, capture=False):
        assert all(value not in str(args) for value in (password, token, model["KBS_LLM_API_KEY"]))
        if "postgres" in args:
            phases.append("cleanup")
            return None
        payload = json.loads(data)
        phases.append(payload["phase"])
        if "identity" in args:
            assert capture and payload == {"phase": "identity", "password": password,
                                          "organization_id": "workswarm", "local_user": True}
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(token).encode())
        assert "manager" in args and "password" not in payload
        assert payload["access_token"] == token and payload["key"] == model["KBS_LLM_API_KEY"]
        assert payload["gateway"] == "https://gateway.example.org"
        if payload["phase"] == "grant" and phases.count("grant") == 1:
            raise subprocess.CalledProcessError(1, "grant")
        return None

    monkeypatch.setattr(provision, "run", runner)
    with pytest.raises(subprocess.CalledProcessError):
        provision.initialize_manager(["compose"], fresh, platform, model)
    assert not marker.exists()
    provision.initialize_manager(["compose"], fresh, platform, model)
    provision.initialize_manager(["compose"], fresh, platform, model)
    assert marker.is_file() and phases == ["identity", "create", "cleanup", "grant"] * 2
    assert not any(capsys.readouterr())


def test_missing_service_image_cannot_qualify_the_bundle():
    images = launcher.enterprise_images
    services = {name: {"image": "example/agent:pinned"} for name in images.SERVICES}
    services["manager"] = {}
    assert not images.inspect_images("docker", Mock(side_effect=AssertionError), services)


def test_shared_listener_is_checked_before_workspace_access(setup, monkeypatch):
    app, _, calls = setup
    services = app["services"]
    services["user-web"].pop("ports")
    services["identity"]["environment"] = {"IDENTITY_DESKTOP_SERVER_ORIGIN": "https://service.example.net:5399"}
    services["desktop-https"] = {"image": "nginx:1.27-alpine",
                                 "ports": [{"host_ip": "0.0.0.0", "published": "5399"}]}
    monkeypatch.setattr(launcher.desktop_tls, "wait_for_services", lambda *_: calls.append(("gateway-probe",)))

    def record_http_probe(*args, **kwargs):
        calls.append(("http-probe",))

    launcher.wait_http.side_effect = record_http_probe
    start()
    stages = [cmd[-1] for cmd in calls if "--no-deps" in cmd or cmd[-1].endswith("-probe")]
    assert stages == ["identity", "user-web", "desktop-https", "gateway-probe", "http-probe"]
    assert launcher.wait_http.call_args.args[:2] == ("http://127.0.0.1:5399", "http://127.0.0.1:8002")


def test_disabling_desktop_origin_stops_gateway_and_reconciles_external_services(setup):
    _, _, calls = setup
    start(desktop_cleared=True)
    reconciled = [cmd[-1] for cmd in calls if "--no-deps" in cmd]
    assert reconciled == ["identity", "user-web"]
    assert any(cmd[:2] == ("docker", "stop") for cmd in calls)


LINKED = {"networks": {"default": {}, "skillhub": {"name": "demo-skills_link"}}}


@pytest.mark.parametrize("organization, local_user", [("workswarm", True), ("example-org", False)])
def test_hub_sources_are_offered_once_and_only_with_the_managed_gallery(
        fresh, monkeypatch, organization, local_user):
    import secrets
    provision = launcher.provision
    # Repeat the installation's organization and local-user choice, or the identity phase would add user1.
    monkeypatch.setattr(provision, "organization", lambda settings: organization)
    monkeypatch.setattr(provision.employee, "local_user_enabled", lambda: local_user)
    password = launcher.first_install.values(fresh / "enterprise/enterprise.env")["ADMIN_PASSWORD"]
    token = secrets.token_urlsafe()
    phases = []

    def runner(*args, data=None, capture=False):
        assert password not in str(args) and token not in str(args)
        payload = json.loads(data)
        phases.append(payload["phase"])
        if payload["phase"] == "identity":
            assert (payload["organization_id"], payload["local_user"]) == (organization, local_user)
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(token).encode())
        assert "manager" in args
        assert payload == {"phase": "sources", "kinds": ["skill", "connector"], "access_token": token}
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(provision, "run", runner)
    log = Mock()
    provision.connect_hub_sources(["compose"], fresh, {"networks": {"default": {}}}, log)
    assert phases == []
    for _ in range(2):
        provision.connect_hub_sources(["compose"], fresh, LINKED, log)
    assert phases == ["identity", "sources"]
    for marker in ("skill-source.ready", "connector-source.ready"):
        assert (fresh / "enterprise" / marker).read_text(encoding="utf-8") == "1\n"
    log.warning.assert_not_called()


def test_upgrade_offers_only_the_new_connector_source(fresh, monkeypatch):
    provision = launcher.provision
    # The administrator may have removed the skill source since the first installation; leave that choice alone.
    (fresh / "enterprise/skill-source.ready").write_text("1\n", encoding="utf-8")
    monkeypatch.setattr(provision, "_admin_token", Mock(return_value="example-token"))
    monkeypatch.setattr(provision, "run", Mock())
    provision.connect_hub_sources(["compose"], fresh, LINKED, Mock())
    payload = json.loads(provision.run.call_args.kwargs["data"])
    assert payload["kinds"] == ["connector"]
    assert (fresh / "enterprise/connector-source.ready").read_text(encoding="utf-8") == "1\n"


def test_hub_source_failure_blocks_first_install_but_existing_install_tries_once(fresh, monkeypatch):
    provision = launcher.provision
    monkeypatch.setattr(provision, "run", Mock(side_effect=subprocess.CalledProcessError(1, "identity")))
    markers = [fresh / "enterprise" / name for name in ("skill-source.ready", "connector-source.ready")]
    log = Mock()
    with pytest.raises(subprocess.CalledProcessError):
        provision.connect_hub_sources(["compose"], fresh, LINKED, log)
    assert not any(marker.exists() for marker in markers)
    (fresh / "enterprise/access.ready").write_text("1\n", encoding="utf-8")
    for _ in range(2):
        provision.connect_hub_sources(["compose"], fresh, LINKED, log)
    assert provision.run.call_count == 2
    assert [marker.read_text(encoding="utf-8") for marker in markers] == ["manual\n", "manual\n"]
    log.warning.assert_called_once()
