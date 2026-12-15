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


def config(services, project, alias, remote):
    return {"name": project, "services": {name: {"image": "example/" + name + ":pinned"} for name in services}, "networks": {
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
        return subprocess.CompletedProcess(args, int("inspect" in args), stdout=b"")

    monkeypatch.setattr(launcher, "docker_path", lambda: "docker")
    monkeypatch.setattr(launcher, "run", runner)
    monkeypatch.setattr(launcher, "wait_http", Mock())
    monkeypatch.setattr(launcher.verify_control_plane, "verify_local_images", Mock())
    monkeypatch.setattr(launcher.verify_control_plane, "verify", Mock())
    return kb, calls


def start(**kwargs):
    launcher.start(["compose", "-f", "app", "-f", "app-overlay"],
                   ["compose", "-f", "kb", "-f", "kb-overlay"], **kwargs)


def test_first_boot_creates_both_networks_before_cross_project_links(setup):
    _, calls = setup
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
    _, calls = setup
    launcher.verify_control_plane.verify_local_images.side_effect = ValueError("image mismatch")
    with pytest.raises(ValueError, match="image mismatch"):
        start()
    assert not any("up" in command for command in calls)


def test_stale_running_control_plane_stops_before_execution(setup):
    _, calls = setup
    launcher.verify_control_plane.verify.side_effect = ValueError("stale container")
    with pytest.raises(ValueError, match="stale container"):
        start()
    assert not any("agentserver" in command for command in calls if "up" in command)


def test_invalid_network_fails_before_any_start(setup):
    kb, calls = setup
    kb["networks"]["enterprise"]["name"] = "wrong"
    with pytest.raises(ValueError, match="network"):
        start()
    assert all("config" in args for args in calls)


def test_missing_mount_fails_before_any_start(setup, tmp_path):
    kb, calls = setup
    kb["services"]["da-engine"]["volumes"] = [
        {"type": "bind", "source": str(tmp_path), "target": "/config/example.json"}]
    with pytest.raises(ValueError, match="Missing bind source"):
        start()
    assert all("config" in args for args in calls)


def test_only_missing_standard_images_are_planned_before_start(setup, capsys):
    kb, calls = setup
    kb["services"]["ojw-knora"]["image"] = "kb-suite/ojw-knora:dev"
    kb["services"]["lf-engine"]["image"] = "kb-suite/loop-forest:current"
    start(plan_only=True)
    assert capsys.readouterr().out.splitlines() == ["build-da", "build-lf", "build-ojw"]
    assert not any("up" in args for args in calls)


def test_missing_image_after_build_does_not_start_partial_stack(setup):
    kb, calls = setup
    kb["services"]["ojw-knora"]["image"] = "kb-suite/ojw-knora:dev"
    with pytest.raises(ValueError, match="build-ojw"):
        start()
    assert not any("up" in args for args in calls)
