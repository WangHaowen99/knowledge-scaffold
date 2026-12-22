"""Validate the documented single-connection setup without secrets or a running IdP."""
import json
import secrets
import subprocess
import sys
from pathlib import Path

import pytest


FEDERATION = Path(__file__).resolve().parents[1] / "federation"
ORIGIN = "http://127.0.0.1:29012"
HTTP_WORKBENCH = "http://desk.example.org:9012"  # NOSONAR(S5332) Offline input to the URL validator.
HTTP_IP = "http://192.0.2.5:9012"  # NOSONAR(S5332) Reserved test address, no network access.
HTTP_ISSUER = "http://id.example.org"  # NOSONAR(S5332) Negative test for insecure provider configuration.
MARKER = secrets.token_urlsafe(24)


def example():
    return json.loads((FEDERATION / "connections.example.json").read_text(encoding="utf-8"))


def configured():
    config = json.loads(json.dumps(example()).replace(
        "https://login.example.org", "http://127.0.0.1:49100"
    ).replace("https://work.example.org", ORIGIN))
    config["connections"][0].update(client_id="synthetic", client_secret=MARKER,
                                    expected_tenant="synthetic")
    return config


def check(tmp_path, data, work_origin=ORIGIN):
    path = tmp_path / "connections.json"
    path.write_text(data, encoding="utf-8")
    result = subprocess.run(  # NOSONAR(S4721) Run the repository checker with the current Python interpreter.
        [sys.executable, "-B", str(FEDERATION / "check_config.py"), str(path), "--work-origin", work_origin],
        capture_output=True, text=True, timeout=10,
    )
    assert MARKER not in result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    return result


def test_template_with_prepared_identity():
    pytest.importorskip("identity_center")
    from identity_center.core.federation.connections import ConnectionFile

    entry, = ConnectionFile.model_validate(configured()).connections
    assert entry.subject_field == "uuid"
    assert entry.subject_prefix == "uuid~"
    assert entry.user_id_strategy == "external_subject"
    assert entry.handoff_access_token is False
    assert entry.logout_url().startswith("http://127.0.0.1:49100/logout?redirect=")


def test_reject_unedited_template_and_duplicate_keys(tmp_path):
    assert check(tmp_path, json.dumps(example())).returncode == 1
    assert check(tmp_path, f'{{"x":"{MARKER}","x":2}}').returncode == 2


@pytest.mark.parametrize("handoff", [True, False, None])
def test_valid_config(tmp_path, handoff):
    data = configured()
    if handoff is None:
        data["connections"][0].pop("handoff_access_token")
    else:
        data["connections"][0]["handoff_access_token"] = handoff
    result = check(tmp_path, json.dumps(data))
    assert result.returncode == 0
    assert ("已开启" if handoff is True else "已关闭") in result.stdout
    assert "uuid~" in result.stdout


def test_explicit_global_id_without_prefix_is_preserved(tmp_path):
    data = configured()
    entry = data["connections"][0]
    entry["subject_field"] = "globalUserID"
    entry.pop("subject_prefix")
    result = check(tmp_path, json.dumps(data))
    assert result.returncode == 0
    assert "仍使用 globalUserID" in result.stdout


@pytest.mark.parametrize("work_origin", [HTTP_WORKBENCH, HTTP_IP, "https://desk.example.org"])
def test_workbench_protocol_is_independent_of_identity_provider(tmp_path, work_origin):
    data = json.dumps(configured()).replace(ORIGIN, work_origin)
    data = data.replace("http://127.0.0.1:49100", "https://id.example.org")
    result = check(tmp_path, data, work_origin)
    assert result.returncode == 0
    assert ("明文" in result.stdout) == work_origin.startswith("http:")
    assert work_origin not in result.stdout + result.stderr


def test_http_workbench_does_not_allow_http_identity_provider(tmp_path):
    data = json.dumps(configured()).replace(ORIGIN, HTTP_WORKBENCH)
    data = data.replace("http://127.0.0.1:49100", HTTP_ISSUER)
    result = check(tmp_path, data, HTTP_WORKBENCH)
    assert result.returncode == 1
    assert "issuer" in result.stderr


def test_workbench_scheme_must_match_callback(tmp_path):
    data = json.dumps(configured()).replace(ORIGIN, "https://desk.example.org:9012")
    result = check(tmp_path, data, HTTP_WORKBENCH)
    assert result.returncode == 1
    assert "redirect_uri" in result.stderr


@pytest.mark.parametrize(("field", "value"), [
    ("redirect_uri", f"{ORIGIN}/wrong"), ("token_endpoint", "https://another.example.org"),
    ("handoff_access_token", "false"), ("handoff_access_token", None), ("user_id_strategy", "generated"),
    ("subject_prefix", ""), ("subject_prefix", 1), ("subject_prefix", " uuid~"),
    ("subject_prefix", "uuid~ "), ("subject_prefix", "uuid ~"),
    ("tenant_field", None), ("organization_id", "__none__"), ("userinfo_auth", "invalid"),
])
def test_mismatch_without_leaking_values(tmp_path, field, value):
    data = configured()
    data["connections"][0][field] = value
    result = check(tmp_path, json.dumps(data))
    assert result.returncode == 1
    assert field in result.stderr or (field == "user_id_strategy" and "external_subject" in result.stderr)


def test_loopback_demo_only_allows_sample_tenant_locally(tmp_path):
    data = configured()
    data["connections"][0]["expected_tenant"] = "sample-tenant"
    assert check(tmp_path, json.dumps(data)).returncode == 0
    remote = json.dumps(data).replace("http://127.0.0.1:49100", "https://id.example.org")
    result = check(tmp_path, remote)
    assert result.returncode == 1 and "expected_tenant" in result.stderr
