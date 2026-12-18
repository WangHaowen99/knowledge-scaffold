"""Offline regression checks for enterprise upgrade decisions and recovery."""

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "swarm/enterprise"), *sys.path]):
    import releases
    import start


def test_preview_does_not_create_settings_or_call_docker(tmp_path, monkeypatch):
    monkeypatch.setattr(start, "docker_path", Mock(side_effect=AssertionError))
    settings = tmp_path / "empty"
    releases.deploy(start, settings, "plan")
    assert not settings.exists()


def test_failed_upgrade_keeps_history_until_recovery_passes(tmp_path, monkeypatch):
    current, candidate = {"version": "original"}, {"version": "next"}
    index = tmp_path / "history.json"
    releases.save(index, {"current": current})
    switch = Mock(side_effect=[subprocess.CalledProcessError(1, "up"), None])
    monkeypatch.setattr(releases, "activate", switch)
    with pytest.raises(ValueError, match="restored"):
        releases.switch(start, tmp_path, current, candidate, {"user-web"})
    assert [call.args[2] for call in switch.call_args_list] == [candidate, current]
    assert json.loads(index.read_text())["current"] == current
    assert not (tmp_path / "pending.json").exists()


def test_missing_volume_stops_before_image_or_container_operation(monkeypatch):
    monkeypatch.setattr(releases, "run", Mock(side_effect=AssertionError))
    record = {"projects": ["app", "kb"], "volumes": {"ojw-knora:/data": "kb_ojw-data"}}
    with pytest.raises(ValueError, match="volumes"):
        releases.restore_check("docker", record, record["projects"], {"kb_redis"})


def test_resume_uses_staged_images_without_rebuilding(tmp_path, monkeypatch):
    record = dict(version="install", projects=["a", "b"], volumes={}, images={}, ids={"da-engine": "staged"}, inputs={})
    monkeypatch.setattr(start, "docker_path", lambda: "docker")
    pin = Mock()
    finish = Mock()
    monkeypatch.setattr(releases, "pin", pin)
    monkeypatch.setattr(releases, "finish_install", finish)
    releases.resume_install(start, tmp_path, tmp_path, "up", [], record, {**record, "inputs": {"execution": "new"}})
    pin.assert_called_once_with("docker", record["ids"])
    assert finish.call_args.args[-1] == record


def test_failed_recovery_is_retried_before_any_upgrade(tmp_path, monkeypatch):
    original = {"version": "v1", "ids": {}}
    activate = Mock(side_effect=[ValueError("not ready"), ValueError("offline"), None])
    monkeypatch.setattr(releases, "activate", activate)
    monkeypatch.setattr(releases, "pin", Mock())
    monkeypatch.setattr(start, "docker_path", lambda: "docker")
    with pytest.raises(ValueError, match="offline"):
        releases.switch(start, tmp_path, original, {"version": "v2"}, {"kb-gateway"})
    assert releases.recover(start, tmp_path, {"current": original}, "up", set())
    assert activate.call_args.args[2:] == (original, {"kb-gateway"})
    assert not (tmp_path / "pending.json").exists()


def test_gateway_changes_do_not_rebuild_adapters_or_execution(tmp_path):
    spec = tmp_path / "knowledge-service.json"
    spec.touch()
    refs = {"kb-gateway": "kb-suite/kb-gateway:dev", "ojw-adapter": "kb-suite/ojw-knora-adapter:dev",
            "gateway": "workswarm-enterprise/execution:local"}
    inputs = {"kb-gateway": "before", "ojw-knora-adapter": "same", "execution": "same"}
    current = {"images": refs, "inputs": inputs, "ids": dict.fromkeys(refs, "saved")}
    candidate = {"images": refs, "inputs": dict(inputs, **{"kb-gateway": "after"}), "ids": {}}
    assert releases.select(current, candidate, {}, spec) == {"kb-gateway"}
    assert candidate["ids"]["gateway"] == "saved"


def test_upgrade_distinguishes_changed_missing_and_unchanged_services():
    current = {"config": {"user-web": "v1", "gateway": "v1", "manager": "v1"}}
    candidate = {"ids": dict.fromkeys(("user-web", "gateway", "manager", "agentserver"), "pinned"),
                 "config": {"user-web": "v2", "gateway": "v1", "manager": "v1", "agentserver": "v1"}}
    running = {"user-web": ("pinned", "running"), "gateway": ("old", "running"), "manager": ("pinned", "exited")}
    assert releases.changed(current, candidate, running) == {"user-web", "gateway"}


def test_release_records_only_managed_data_volumes():
    service = {"volumes": [{"type": "bind", "source": "example", "target": "/config"},
                           {"type": "volume", "source": "store", "target": "/data"}]}
    project = {"services": {"selected": service, "other": service}, "volumes": {"store": {"name": "project_store"}}}
    assert releases.volumes(project, ["selected"]) == {"selected:/data": "project_store"}


def test_failed_shared_port_switch_restores_original_port_owner(tmp_path, monkeypatch):
    previous = {"version": "original", "images": {"user-web": "demo"}}
    candidate = {"version": "next", "images": {"user-web": "demo", "desktop-https": "nginx"}}
    activation = Mock(side_effect=[ValueError("gateway unavailable"), None])
    monkeypatch.setattr(releases, "activate", activation)
    with pytest.raises(ValueError, match="previous release restored"):
        releases.switch(start, tmp_path, previous, candidate, set())
    assert [call.args[2] for call in activation.call_args_list] == [candidate, previous]
    assert all(call.args[3] == {"desktop-https", "user-web"} for call in activation.call_args_list)
    assert not (tmp_path / "pending.json").exists()


@pytest.mark.parametrize("authz", [False, True])
def test_build_inputs_and_sources_follow_knowledge_mode(tmp_path, monkeypatch, authz):
    import build_plan
    refs = {name: {"sha": "1" * 40} for name in ("solution", "core", "runtime")}
    refs["solution"]["trees"] = dict.fromkeys(build_plan.TREES, "1" * 40)
    if not authz:
        refs["ojw-knora"] = {"sha": "1" * 40}
    inputs = build_plan.inputs(refs, authz=authz)
    assert ("authz" in inputs) is authz
    assert ("authz-admin" in inputs) is authz
    assert ("ojw-knora" in inputs) is not authz
    assert ("weknora-adapter" in inputs) is not authz
    for name, prefix in build_plan.SOURCES.items():
        monkeypatch.setenv(prefix + "_URL", f"https://source.example.net/{name}")
        monkeypatch.setenv(prefix + "_BRANCH", "main")
        monkeypatch.delenv(prefix + "_REF", raising=False)
    monkeypatch.setenv("KBS_CACHE_PATH", str(tmp_path))
    git = Mock(return_value="1" * 40)
    monkeypatch.setattr(build_plan, "git", git)
    monkeypatch.setattr(build_plan, "solution_trees", lambda *args: refs["solution"]["trees"])
    selected = build_plan.sources({}, True, Mock(), authz=authz)
    assert ("ojw-knora" in selected) is not authz
    assert git.call_count == (3 if authz else 4)
