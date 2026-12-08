"""Synthetic checks for independent Auth network ownership."""

import importlib.util
import json
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).with_name("auth_network_owner.py")
spec = importlib.util.spec_from_file_location("auth_network_owner", SCRIPT)
network_owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(network_owner)


def test_accepts_matching_owner_network_container_and_account_mount(tmp_path):
    owner = tmp_path / "onto-auth"
    state_file = owner / "deploy/state/ownership.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps({
        "step": "completed", "ownerDir": str(owner), "consumerNetworks": {"default": "onto-auth-network"},
        "freshInstallFingerprint": "synthetic-fingerprint", "targetProject": "onto-auth",
        "container": "onto-auth-auth-server", "dataIdentity": ["volume", "synthetic-account-volume"],
    }))
    network = {"Name": "onto-auth-network", "Labels": {"auth.independent.install": "synthetic-fingerprint"}}
    container = {
        "Config": {"Labels": {"com.docker.compose.project": "onto-auth"}},
        "State": {"Running": True},
        "NetworkSettings": {"Networks": {"onto-auth-network": {"Aliases": ["auth-server"]}}},
        "Mounts": [{"Destination": "/data", "Type": "volume", "Name": "synthetic-account-volume"}],
    }
    with mock.patch.object(network_owner, "inspect", side_effect=[network, container]):
        assert network_owner.verify("onto-auth-network", owner)
    container["Mounts"][0]["Name"] = "unrelated-volume"
    with mock.patch.object(network_owner, "inspect", side_effect=[network, container]):
        assert not network_owner.verify("onto-auth-network", owner)


def test_rejects_an_unrelated_network_before_inspecting_container(tmp_path):
    owner = tmp_path / "onto-auth"
    state_file = owner / "deploy/state/ownership.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps({
        "step": "completed", "ownerDir": str(owner), "consumerNetworks": {"default": "onto-auth-network"},
        "freshInstallFingerprint": "synthetic-fingerprint", "targetProject": "onto-auth",
        "container": "onto-auth-auth-server", "dataIdentity": ["volume", "synthetic-account-volume"],
    }))
    with mock.patch.object(network_owner, "inspect", return_value={"Name": "onto-auth-network", "Labels": {}}) as inspect:
        assert not network_owner.verify("onto-auth-network", owner)
    assert inspect.call_count == 1


def test_inspect_uses_absolute_docker_path_without_shell():
    completed = mock.Mock(stdout='[{"Name": "onto-auth-network"}]')
    with mock.patch.object(network_owner.shutil, "which", return_value="/usr/bin/docker"), \
            mock.patch.object(network_owner.subprocess, "run", return_value=completed) as run:
        assert network_owner.inspect("network", "onto-auth-network") == {"Name": "onto-auth-network"}
    run.assert_called_once_with(
        ["/usr/bin/docker", "network", "inspect", "--", "onto-auth-network"],
        shell=False, capture_output=True, text=True, check=True, timeout=15,
    )


def test_inspect_rejects_invalid_target_before_running_docker():
    with mock.patch.object(network_owner.shutil, "which") as which, \
            mock.patch.object(network_owner.subprocess, "run") as run:
        for kind, name in (("image", "example"), ("network", "--format"), ("container", "bad/name")):
            try:
                network_owner.inspect(kind, name)
            except ValueError:
                pass
            else:
                raise AssertionError("Invalid Docker inspect target was accepted")
    which.assert_not_called()
    run.assert_not_called()
