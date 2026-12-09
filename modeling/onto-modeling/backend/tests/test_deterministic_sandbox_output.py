"""Synthetic regression cases for bounded, complete sandbox JSON output."""
import base64
import io
import json
import subprocess
import sys
import zipfile

import pytest

from app.services import deterministic_verification as verification


def run_output(stdout):
    client = verification._sandbox
    archive = io.BytesIO()
    # Match production bundles so large synthetic output fits Linux's per-argument limit.
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("synthetic.py", "print(" + repr(stdout) + ")")
    done = subprocess.run(
        [sys.executable, "-I", "-c", client.RUNNER,
         base64.b64encode(archive.getvalue()).decode("ascii"), "synthetic.py",
         base64.b64encode(b"[[]]").decode("ascii"), str(client.OUTPUT_LIMIT), "5"],
        capture_output=True, text=True, check=True, timeout=15,
    )
    return client._parse_results(done.stdout, 1)[0]


def test_complete_json_survives_preview_truncation():
    expected = {"items": [{"id": n, "description": "synthetic " * 100} for n in range(5)]}
    result = run_output(json.dumps(expected))
    assert result["stdout_truncated"] is True
    actual, reason = verification._json_output(result, role="Handler")
    assert reason == ""
    assert actual == expected


@pytest.mark.parametrize("text", [
    '{"padding":"' + 'x' * 2000 + '","value":1,"value":2}',
    '{"padding":"' + 'x' * 2000 + '","value":NaN}',
    '{"padding":"' + 'x' * 2000 + '","value":1e9999}',
])
def test_full_output_retains_strict_json_checks(text):
    actual, reason = verification._json_output(run_output(text), role="Handler")
    assert actual is None
    assert "不是严格 JSON" in reason


@pytest.mark.parametrize("text", ["x" * 66000, "合成" * 12000], ids=["ascii-limit", "utf8-limit"])
def test_full_output_byte_limit_is_explicit(text):
    result = run_output(json.dumps({"value": text}, ensure_ascii=False))
    assert result["stdout_full"] is None
    actual, reason = verification._json_output(result, role="Parser")
    assert actual is None
    assert "完整输出未返回" in reason


def test_legacy_gateway_truncation_does_not_look_like_invalid_json():
    result = {"exit_code": 0, "stdout_is_json": True,
              "stdout": '{"value":', "stdout_truncated": True}
    actual, reason = verification._json_output(result, role="Handler")
    assert actual is None
    assert "网关需要升级" in reason


def test_legacy_gateway_complete_output_remains_compatible():
    result = {"exit_code": 0, "stdout_is_json": True, "stdout": '{"value":1}'}
    assert verification._json_output(result, role="Handler") == ({"value": 1}, "")
