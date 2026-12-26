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


@pytest.mark.parametrize("filename", ["01-demo.md", "06-demo.md"])
def test_handbook_change_rebuilds_only_gateway(tmp_path, monkeypatch, filename):
    import build_plan
    monkeypatch.setattr(build_plan.images, "SUITE", tmp_path)
    gateway = tmp_path / "service/kb-gateway"
    package = gateway / "kb_gateway"
    (package / "manual").mkdir(parents=True)
    for path in (gateway / "Dockerfile", gateway / "pyproject.toml", package / "manual_bundle.py"):
        path.write_text("synthetic")
    chapter = package / "manual" / filename
    chapter.write_text("before")
    before = build_plan.images.digest_files(build_plan._context_inputs(gateway))
    chapter.write_text("after")
    after = build_plan.images.digest_files(build_plan._context_inputs(gateway))
    assert before != after
    spec = tmp_path / "spec"
    spec.touch()
    refs = {"kb-gateway": "kb-suite/kb-gateway:knowledge", "authz": "kb-suite/authz:knowledge"}
    old = {"images": refs, "inputs": {"kb-gateway": before, "authz": "same"}, "ids": dict.fromkeys(refs, "saved")}
    new = {"images": refs, "inputs": {"kb-gateway": after, "authz": "same"}, "ids": {}}
    assert releases.select(old, new, {}, spec) == {"kb-gateway"}


@pytest.mark.parametrize("matches", [False, True])
def test_retained_gateway_is_checked_against_standard_build_labels(monkeypatch, matches):
    qualified = Mock(return_value=matches)
    monkeypatch.setattr(releases, "build_qualified", qualified)
    record = {"images": {"kb-gateway": "kb-suite/kb-gateway:knowledge"},
              "inputs": {"kb-gateway": "current"}, "ids": {"kb-gateway": "local"}}
    targets = set()
    releases.check_gateway("docker", record, targets)
    qualified.assert_called_once_with("docker", "local", "kb-gateway", "current")
    assert targets == (set() if matches else {"kb-gateway"})


def test_stale_gateway_build_cannot_be_pinned(tmp_path, monkeypatch):
    candidate = {"version": "v2", "images": {"kb-gateway": "kb-suite/kb-gateway:knowledge"},
                 "inputs": {"kb-gateway": "new"}, "ids": {}, "refs": {}}
    monkeypatch.setattr(start, "docker_path", Mock(return_value="docker"))
    monkeypatch.setattr(start, "check_storage", Mock())
    monkeypatch.setattr(releases.build_plan, "build", Mock())
    monkeypatch.setattr(releases, "record_built_images", Mock())
    monkeypatch.setattr(releases, "image_ids", Mock(return_value={"kb-suite/kb-gateway:deploy-v2": "stale"}))
    monkeypatch.setattr(releases, "build_qualified", Mock(return_value=False))
    pin = Mock()
    monkeypatch.setattr(releases, "pin", pin)
    with pytest.raises(ValueError, match="gateway build inputs"):
        releases.materialize(start, candidate, {"kb-gateway"}, tmp_path / "v2", tmp_path / "spec")
    pin.assert_not_called()


def test_offline_gateway_change_switches_even_when_compose_is_unchanged(tmp_path, monkeypatch):
    current = {"version": "old", "ids": {"kb-gateway": "old-image"}, "config": {"kb-gateway": "same"}}
    new = {**current, "version": "next", "ids": {"kb-gateway": "new-image"}}
    switch = Mock()
    for method in ("materialize", "snapshot", "platform_names", "knowledge_names"):
        monkeypatch.setattr(releases, method, Mock())
    monkeypatch.setattr(releases, "switch", switch)
    running = {"kb-gateway": ("old-image", "running")}
    releases.apply(start, tmp_path, tmp_path, current, new, set(), [], [], running, tmp_path / "spec")
    switch.assert_called_once_with(start, tmp_path, current, new, {"kb-gateway"})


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


def test_authz_admin_input_fingerprint_includes_frontend(tmp_path, monkeypatch):
    import build_plan
    refs = {name: {"sha": "1" * 40} for name in ("solution", "core", "runtime")}
    refs["solution"]["trees"] = dict.fromkeys(build_plan.TREES, "1" * 40)
    captured = {}
    real_digest = build_plan.images.digest_files

    def spy_digest(paths):
        if any(Path(p).parent.name == "authz-admin" for p in paths):
            captured["paths"] = [Path(p).name for p in paths]
        return real_digest(paths)

    monkeypatch.setattr(build_plan.images, "digest_files", spy_digest)
    build_plan.inputs(refs, authz=True, backends=("dap", "weknora"))
    assert "frontend" in captured.get("paths", [])
    assert "authz_admin" in captured.get("paths", [])



def test_retried_first_install_reuses_built_images_with_matching_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(start, "docker_path", lambda: "/usr/bin/docker")
    root = tmp_path / "releases"
    root.mkdir()
    candidate = {
        "version": "v2",
        "images": {"da-engine": "kb-suite/deepanalyze-java:current",
                   "agentserver": "workswarm-enterprise/execution:local",
                   "user-web": "workswarm-enterprise/user-web:local"},
        "inputs": {"deepanalyze-java": "same", "execution": "same", "user-web": "changed"},
        "ids": {},
    }
    releases.save(releases.build_cache_path(root), {
        "deepanalyze-java": {"inputs": "same", "image": "sha256:da"},
        "execution": {"inputs": "same", "image": "sha256:exec"},
        "user-web": {"inputs": "old", "image": "sha256:web-old"},
    })
    calls = []

    ids = {"sha256:da": "sha256:da", "sha256:exec": "sha256:exec", "sha256:web-old": "sha256:web-old"}

    def run(*args, **kwargs):
        calls.append(args)
        if len(args) >= 3 and args[1] == "image" and args[2] == "inspect":
            out = "\n".join(ids.get(a, "sha256:" + a.split(":")[-1]) for a in args[args.index("--") + 1:])
            return subprocess.CompletedProcess(args, 0, stdout=(out + "\n").encode())
        return subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setattr(releases, "run", run)
    releases.reuse_built_images("/usr/bin/docker", root, candidate)
    tagged = {call[-1]: call[-2] for call in calls if call[1] == "image" and call[2] == "tag"}
    assert tagged == {"kb-suite/deepanalyze-java:current": "sha256:da",
                      "workswarm-enterprise/execution:local": "sha256:exec"}
    assert candidate["ids"] == {"da-engine": "sha256:da", "agentserver": "sha256:exec"}


def test_failed_build_records_images_that_were_built(tmp_path, monkeypatch):
    monkeypatch.setattr(start, "docker_path", lambda: "/usr/bin/docker")
    monkeypatch.setattr(start, "check_storage", Mock())
    root = tmp_path / "releases"
    root.mkdir()
    candidate = {"version": "v1", "images": {"da-engine": "kb-suite/deepanalyze-java:current"},
                 "inputs": {"deepanalyze-java": "fp"}, "ids": {}, "refs": {}}

    def run(*args, **kwargs):
        if len(args) >= 3 and args[1] == "image" and args[2] == "inspect":
            n = len(args) - args.index("--") - 1
            return subprocess.CompletedProcess(args, 0, stdout=("sha256:da\n" * n).encode())
        return subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setattr(releases, "run", run)
    monkeypatch.setattr(releases, "pin", Mock())


    def failing_build(targets, refs, tag, spec, **_kwargs):
        raise ValueError("build failed")

    monkeypatch.setattr(releases.build_plan, "build", failing_build)
    with pytest.raises(ValueError, match="build failed"):
        releases.materialize(start, candidate, {"deepanalyze-java"}, root / "v1", tmp_path / "spec.json")
    cache = json.loads(releases.build_cache_path(root).read_text())
    assert cache == {"deepanalyze-java": {"inputs": "fp", "image": "sha256:da"}}


def test_preloaded_authz_images_are_reused_without_rebuilding(tmp_path):
    spec = tmp_path / "knowledge-service.json"
    spec.touch()
    refs = {"authz": "kb-suite/authz:knowledge", "authz-admin": "kb-suite/authz-admin:knowledge",
            "kb-gateway": "kb-suite/kb-gateway:knowledge"}
    inputs = {"authz": "a", "authz-admin": "b", "kb-gateway": "c"}
    candidate = {"images": refs, "inputs": inputs, "ids": {}}
    local = {"kb-suite/authz:knowledge": "sha256:authz", "kb-suite/authz-admin:knowledge": "sha256:admin",
             "kb-suite/kb-gateway:knowledge": "sha256:gw"}
    assert releases.select({}, candidate, local, spec) == set()
    assert candidate["ids"] == {"authz": "sha256:authz", "authz-admin": "sha256:admin", "kb-gateway": "sha256:gw"}


def test_authz_admin_ui_change_rebuilds_only_its_image(tmp_path, monkeypatch):
    import build_plan
    refs = {name: {"sha": "1" * 40} for name in ("solution", "core", "runtime")}
    refs["solution"]["trees"] = dict.fromkeys(build_plan.TREES, "1" * 40)
    monkeypatch.setattr(build_plan.images, "SUITE", tmp_path)
    monkeypatch.setattr(build_plan, "SERVICE", tmp_path / "service")
    monkeypatch.setattr(build_plan.images, "fingerprint", lambda role: role)
    monkeypatch.setattr(build_plan, "GROUPS", {"build-enterprise": (), "build-gateway": ("authz-admin",)})
    monkeypatch.setattr(build_plan.images, "input_files", lambda path: sorted(path.rglob("*.js")))
    asset = build_plan.SERVICE / "authz-admin/frontend/src/ui.js"
    asset.parent.mkdir(parents=True)
    asset.write_text("before")
    previous = build_plan.inputs(refs, authz=True)
    asset.write_text("after")
    updated = build_plan.inputs(refs, authz=True)
    assert {role for role in updated if previous[role] != updated[role]} == {"authz-admin"}


def test_offline_sources_skip_network_resolution(tmp_path, monkeypatch):
    import build_plan
    refs = {name: {"sha": "1" * 40} for name in ("solution", "core", "runtime")}
    refs["solution"]["trees"] = dict.fromkeys(build_plan.TREES, "2" * 40)
    path = tmp_path / "offline.json"
    path.write_text(json.dumps(refs))
    monkeypatch.setenv("KBS_OFFLINE_SOURCES", str(path))
    monkeypatch.setattr(build_plan, "git", Mock(side_effect=AssertionError))
    assert build_plan.sources({}, False, Mock(), authz=True) == refs
    assert build_plan.inputs(refs, authz=True, backends=("dap", "weknora"))
    refs.pop("core")
    path.write_text(json.dumps(refs))
    with pytest.raises(ValueError, match="KBS_OFFLINE_SOURCES"):
        build_plan.sources({}, False, Mock(), authz=True)


def test_build_qualified_verifies_kb_suite_image_input_label(monkeypatch):
    def inspect_ok(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=b"fp123 authz-admin\n")

    def inspect_stale(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=b"oldfp authz-admin\n")

    def inspect_unlabeled(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=b"<no value> <no value>\n")

    monkeypatch.setattr(releases, "run", inspect_ok)
    assert releases.build_qualified("/usr/bin/docker", "kb-suite/authz-admin:knowledge", "authz-admin", "fp123")
    monkeypatch.setattr(releases, "run", inspect_stale)
    assert not releases.build_qualified("/usr/bin/docker", "kb-suite/authz-admin:knowledge", "authz-admin", "fp123")
    monkeypatch.setattr(releases, "run", inspect_unlabeled)
    assert not releases.build_qualified("/usr/bin/docker", "kb-suite/authz-admin:knowledge", "authz-admin", "fp123")


def test_context_inputs_automatically_pick_up_new_service_assets(tmp_path):
    import build_plan
    svc = tmp_path / "svc"
    (svc / "frontend").mkdir(parents=True)
    (svc / "tests").mkdir()
    (svc / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (svc / "README.md").write_text("doc\n", encoding="utf-8")
    (svc / "tests/test_x.py").write_text("pass\n", encoding="utf-8")
    (svc / "frontend/app.js").write_text("console.log(1)\n", encoding="utf-8")
    names = [p.name for p in build_plan._context_inputs(svc)]
    assert "Dockerfile" in names and "frontend" in names
    assert "tests" not in names and "README.md" not in names


def test_all_apt_dockerfiles_support_apt_mirror():
    repo_root = Path(__file__).resolve().parents[4]
    missing = []
    for dockerfile in sorted(repo_root.glob("kb-suite/**/Dockerfile*")):
        if not dockerfile.is_file():
            continue
        text = dockerfile.read_text(encoding="utf-8")
        if "apt-get" in text and "ARG APT_MIRROR" not in text:
            missing.append(str(dockerfile.relative_to(repo_root)))
    assert missing == []


