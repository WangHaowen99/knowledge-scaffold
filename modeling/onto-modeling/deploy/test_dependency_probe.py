"""Dependency checks for an offline Modeling install on a shared Docker network."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pytest


SCRIPT = Path(__file__).with_name("dependency_probe.py")
spec = importlib.util.spec_from_file_location("modeling_dependency_probe", SCRIPT)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def invoke(path, *extra):
    arguments = ["dependency_probe.py", "--image", "onto:test", "--network", "auth-net",
                 "--auth-url", "https://auth.example.com", "--issuer", "https://issuer.example.org",
                 "--audience", "audience", "--consumer-url", "https://backend.example.net",
                 "--state-file", str(path), *extra]
    with mock.patch.object(sys, "argv", arguments):
        return probe.main()


def test_missing_dependencies_wait_and_then_verify(tmp_path):
    path = tmp_path / ".dependencies.json"
    with mock.patch.object(probe, "probe", side_effect=[["auth", "consumer"], [], []]), \
         mock.patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
        assert invoke(path) == 0
        assert json.loads(path.read_text())["phase"] == "waiting-dependencies"
        assert invoke(path, "--verify") == 0
        assert json.loads(path.read_text())["phase"] == "ready"
        assert invoke(path, "--verify") == 0
        assert run.call_count == 6


def test_pending_verify_preserves_waiting_and_wrong_contract_fails(tmp_path):
    path = tmp_path / ".dependencies.json"
    with mock.patch.object(probe, "probe", return_value=["auth"]):
        assert invoke(path) == 0
        assert invoke(path, "--verify") == 1
        assert invoke(path, "--require-ready") == 2
    assert json.loads(path.read_text())["phase"] == "waiting-dependencies"
    content = json.loads(path.read_text())
    content["authIssuer"] = "https://different-issuer.example.org"
    path.write_text(json.dumps(content))
    with mock.patch.object(probe, "probe") as network_probe:
        assert invoke(path, "--verify") == 2
        network_probe.assert_not_called()


def test_healthy_dependencies_alone_do_not_claim_modeling_ready(tmp_path):
    path = tmp_path / ".dependencies.json"
    with mock.patch.object(probe, "probe", return_value=[]), \
         mock.patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=1)):
        assert invoke(path) == 0
        assert json.loads(path.read_text())["phase"] == "verifying-service"
        assert invoke(path, "--verify") == 2
    assert json.loads(path.read_text())["phase"] == "verifying-service"


def test_existing_upgrade_check_does_not_replace_dependency_state(tmp_path):
    path = tmp_path / ".dependencies.json"
    with mock.patch.object(probe, "probe", return_value=[]):
        assert invoke(path) == 0
        original = path.read_bytes()
        assert invoke(path, "--check-only", "--require-ready") == 0
    assert path.read_bytes() == original


def test_waiting_install_rejects_image_change(tmp_path):
    path = tmp_path / ".dependencies.json"
    with mock.patch.object(probe, "probe", return_value=["auth"]):
        assert invoke(path) == 0
        original = path.read_bytes()
        with mock.patch.object(sys, "argv", ["dependency_probe.py", "--image", "onto:new",
                                            "--network", "auth-net", "--auth-url", "https://auth.example.com",
                                            "--issuer", "https://issuer.example.org", "--audience", "audience",
                                            "--consumer-url", "https://backend.example.net", "--state-file", str(path)]):
            assert probe.main() == 2
    assert path.read_bytes() == original


def test_probe_uses_existing_image_without_pulling():
    with mock.patch.object(probe.shutil, "which", return_value="/usr/bin/docker"), \
         mock.patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout='["auth"]')) as run:
        assert probe.probe("onto:test", "auth-net", "https://auth.example.com", "issuer", "https://consumer.example.net") == ["auth"]
    assert run.call_args.args[0][:6] == ["/usr/bin/docker", "run", "--rm", "--pull", "never", "--network"]


def test_probe_rejects_docker_option_in_image_or_network():
    with mock.patch.object(subprocess, "run") as run:
        with pytest.raises(ValueError, match="image reference"):
            probe.probe("--privileged", "auth-net", "https://auth.example.com", "issuer",
                        "https://consumer.example.net")
        with pytest.raises(ValueError, match="network name"):
            probe.probe("onto:test", "--host", "https://auth.example.com", "issuer",
                        "https://consumer.example.net")
    run.assert_not_called()


ROLE_PROBE_RUNNER = r'''
import io
import json
import sys
from unittest import mock

payload = json.load(sys.stdin)
roles = payload.get("roles")

def fetch(url, **kwargs):
    body = {}
    if url.endswith('openid-configuration'):
        body = {"issuer": "synthetic-issuer"}
    elif url.endswith('jwks.json'):
        body = {"keys": [{"kty": "RSA", "alg": "RS256"}]}
    elif url.endswith('capabilities'):
        body = {} if roles is None else {"roles_supported": roles}
    response = io.BytesIO(json.dumps(body).encode())
    response.status = 200
    return response

with mock.patch("urllib.request.urlopen", side_effect=fetch):
    exec(payload.get("probe"), {"__name__": "__main__"})
'''


@pytest.mark.parametrize("roles,expected", [(["user", "admin", "ops"], 0), (["user", "admin"], 3), (None, 0)])
def test_live_probe_role_capability_contract(monkeypatch, roles, expected):

    monkeypatch.setenv("PROBE_AUTH_URL", "https://auth.example.com")
    monkeypatch.setenv("PROBE_CONSUMER_URL", "https://consumer.example.com")
    monkeypatch.setenv("PROBE_AUTH_ISSUER", "synthetic-issuer")
    # Run the real process entry script with synthetic HTTP responses and no shell.
    result = subprocess.run(  # NOSONAR(S4721): fixed test runner; stdin contains local code and synthetic data only.
        [sys.executable, "-c", ROLE_PROBE_RUNNER],
        input=json.dumps({"probe": probe.PROBE, "roles": roles}),
        text=True, capture_output=True, timeout=10, check=False, shell=False,
    )
    assert result.returncode == expected, result.stderr
    if expected:
        assert result.stdout == ""
        assert result.stderr == ""
    else:
        assert json.loads(result.stdout) == []
        assert bool(result.stderr) == (roles is None)
        if roles is None:
            assert "Auth ops capability is unknown" in result.stderr
