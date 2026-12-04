"""Verify that an existing Docker network belongs to an independent Auth owner."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys


def inspect(kind: str, name: str):
    if kind not in ("network", "container") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("Invalid Docker inspect target")
    docker = shutil.which("docker")
    if not docker or not Path(docker).is_absolute():
        raise FileNotFoundError("Docker executable is unavailable")
    result = subprocess.run(  # NOSONAR(S4721): validated Docker argv; shell is disabled
        [docker, kind, "inspect", "--", name],
        shell=False, capture_output=True, text=True, check=True, timeout=15,
    )
    return json.loads(result.stdout)[0]


def verify(network: str, owner: Path) -> bool:
    state_file = owner / "deploy/state/ownership.json"
    if owner.is_symlink() or state_file.is_symlink() or not state_file.is_file():
        return False
    state = json.loads(state_file.read_text(encoding="utf-8"))
    if (state.get("step") != "completed"
            or state.get("ownerDir") != str(owner.resolve())
            or state.get("consumerNetworks", {}).get("default") != network):
        return False
    fingerprint = state.get("freshInstallFingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        return False
    resource = inspect("network", network)
    if (resource.get("Name") != network
            or resource.get("Labels", {}).get("auth.independent.install") != fingerprint):
        return False
    container_name = state.get("container")
    project = state.get("targetProject")
    if not isinstance(container_name, str) or not isinstance(project, str):
        return False
    container = inspect("container", container_name)
    attachment = container.get("NetworkSettings", {}).get("Networks", {}).get(network, {})
    account_mount = state.get("dataIdentity")
    if (not isinstance(account_mount, list) or len(account_mount) != 2
            or account_mount[0] not in ("volume", "bind")):
        return False
    matching_mount = any(
        mount.get("Destination") == "/data"
        and mount.get("Type") == account_mount[0]
        and (mount.get("Name") if account_mount[0] == "volume" else mount.get("Source")) == account_mount[1]
        for mount in container.get("Mounts", [])
    )
    return (container.get("Config", {}).get("Labels", {}).get("com.docker.compose.project") == project
            and container.get("State", {}).get("Running") is True
            and matching_mount
            and "auth-server" in attachment.get("Aliases", []))


if __name__ == "__main__":
    try:
        raise SystemExit(0 if verify(sys.argv[1], Path(sys.argv[2])) else 1)
    except (IndexError, OSError, ValueError, KeyError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise SystemExit(1)
