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

import pytest

HERE = Path(__file__).resolve().parents[1] / "swarm/enterprise"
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


@pytest.mark.parametrize("names", [[], "dap", None, ["weknora"], ["dap", "dap"], [{}]])
def test_invalid_selection_is_refused(settings, names):
    (settings / "enterprise-start.json").write_text(json.dumps({"knowledge_backends": names}))
    with pytest.raises(ValueError, match="knowledge_backends"):
        start.projects(settings)


def test_does_not_fall_back_to_private_acl(settings):
    with pytest.raises(ValueError, match="knowledge_backends"):
        start.projects(settings)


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


def test_bootstrap_is_idempotent(tmp_path):
    env = dict(os.environ, KBS_SECRETS_DIR=tmp_path.as_posix())
    script = HERE.parents[1] / "kbsuite.sh"
    if os.name == "nt":
        # Windows cannot execute the shell script via its shebang.
        shell = Path(shutil.which("git.exe")).parents[1] / "bin/bash.exe"
        command = [str(shell), script.as_posix()]
    else:
        command = [str(script)]
    def bootstrap():
        subprocess.run(  # NOSONAR(S4721) Absolute repository script path and fixed bootstrap action
            [*command, "bootstrap-enterprise-authz"], env=env, check=True,
        )
        return {path.name: path.read_bytes() for path in tmp_path.glob("*.env")}
    first = bootstrap()
    assert set(first) == {"enterprise-authz.env", "keys.env", "gateway.env", "da-platform.env"}
    assert first == bootstrap()
    assert len(first["enterprise-authz.env"].splitlines()) == 4


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker Compose required to render profiles")
@pytest.mark.parametrize("names", [["dap"], ["ojw"], ["ojw", "dap"]])
def test_knowledge_deployment(settings, names, monkeypatch):
    (settings / "enterprise-start.json").write_text(json.dumps({"knowledge_backends": names}))
    credentials(settings / "gateway.env", *(f"KBGW_{n.upper()}_ADAPTER_KEY" for n in names))
    if "dap" in names:
        credentials(settings / "da-platform.env", "DAP_DB_PASSWORD")
    app, kb = start.projects(settings)
    def render(cmd):
        return json.loads(start.run(*cmd, "config", "--format", "json", capture=True).stdout)
    platform, knowledge = render(app), render(kb)
    start.check_networks(platform, knowledge)
    start.check_authorization(platform, knowledge, names)
    services = knowledge["services"]
    assert not any(n.startswith("weknora") for n in services)
    for name in start.PROVIDERS:
        assert (f"{name}-adapter" in services) == (name in names)
    entries = json.loads(knowledge["configs"]["enterprise-backends"]["content"])["backends"]
    assert {e["id"] for e in entries} == set(names)
    assert [e["id"] for e in entries if e["default"]] == ["dap" if "dap" in names else "ojw"]
    assert all(e["authz"] for e in entries)
    target = platform["services"]["manager-web"]["environment"]["MANAGER_WEB_AUTHZ_ADMIN_TARGET"]
    assert target == "http://authz-admin:8080"  # NOSONAR(S5332) Internal Compose route asserted offline
    for name in start.AUTHORIZATION:
        assert not services[name].get("ports")
    assert not services["authz-admin"].get("build")
    assert "AUTHZ_ADMIN_KEY" not in services["kb-gateway"]["environment"]
    assert "AUTHZ_ACCESS_KEY" not in services["authz-admin"]["environment"]
    calls = []
    def record(*args, **kwargs):
        calls.append(args)
        if "ps" in args:
            return subprocess.CompletedProcess(args, 0, stdout=args[-1].encode())
        if "{{.Image}}" in args:
            images = [f"image-{name}" for name in args[args.index("{{.Image}}") + 1:]]
            return subprocess.CompletedProcess(args, 0, stdout="\n".join(images).encode())
        return subprocess.CompletedProcess(args, 0, stdout=b"")
    monkeypatch.setattr(start, "run", record)
    monkeypatch.setattr(start.provision, "run", record)
    monkeypatch.setattr(start, "read_project", lambda cmd, _: platform if cmd == app else knowledge)
    ready = MagicMock()
    monkeypatch.setattr(start, "wait_http", ready)
    monkeypatch.setattr(start, "missing_builds", lambda *args: [])
    local = MagicMock()
    running = MagicMock()
    monkeypatch.setattr(start.verify_control_plane, "verify_local_images", local)
    monkeypatch.setattr(start.verify_control_plane, "verify", running)
    start.start(app, kb, backends=names)
    controls = ("identity", "manager", "manager-web")
    local.assert_called_once_with({key: platform["services"][key]["image"] for key in controls})
    running.assert_called_once_with({key: f"image-{key}" for key in controls})
    assert ready.call_args.kwargs == {"authorized": True, "check_identity": False}
    stages = [cmd[-1] for cmd in calls if "up" in cmd or "run" in cmd]
    assert stages.index("authz-postgres") < stages.index("authz-migrate") < stages.index("authz-admin")
    assert stages.index("authz-admin") < stages.index("manager-web") < stages.index("user-web")
    assert any("bootstrap-deepanalyze.sh" in cmd[-1] for cmd in calls) == ("dap" in names)
    assert all("--no-recreate" not in cmd for cmd in calls if "up" in cmd)
    calls.clear()
    running.side_effect = ValueError("stale control plane")
    with pytest.raises(ValueError, match="stale control plane"):
        start.start(app, kb, backends=names)
    assert not any("user-web" in cmd for cmd in calls if "up" in cmd)
    calls.clear()
    local.side_effect = ValueError("unqualified image")
    with pytest.raises(ValueError, match="unqualified image"):
        start.start(app, kb, backends=names)
    assert not any("up" in cmd for cmd in calls)
    adapter = services[f"{names[0]}-adapter"]
    for exposure in ({"ports": [{"target": 8080, "published": "8080"}]}, {"network_mode": "host"}):
        with patch.dict(adapter, exposure), pytest.raises(ValueError, match="private Compose network"):
            start.check_authorization(platform, knowledge, names)
    services["kb-gateway"]["environment"]["KBGW_AUTHZ_MODE"] = "off"
    with patch.object(start.LOG, "warning") as warning:
        start.check_authorization(platform, knowledge, names)
    warning.assert_called_once()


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
