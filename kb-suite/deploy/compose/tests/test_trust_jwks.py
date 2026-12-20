"""Exercise public-key export without contacting Docker or a real deployment."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ENTERPRISE = Path(__file__).resolve().parents[1] / "swarm/enterprise"


@pytest.fixture
def exporter(monkeypatch):
    monkeypatch.syspath_prepend(str(ENTERPRISE))
    spec = importlib.util.spec_from_file_location("trust_jwks", ENTERPRISE / "trust_jwks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "executable", lambda name: Path("/synthetic/docker"))
    return module


def synthetic_jwks():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import jwt
    public = Ed25519PrivateKey.generate().public_key()
    key = json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(public))
    return {"keys": [{**key, "kid": "synthetic", "alg": "EdDSA", "use": "sig"}]}


def test_stdout_and_file(exporter, monkeypatch, tmp_path, capsys):
    jwks = synthetic_jwks()
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        output = b"synthetic-container\n" if args[1] == "ps" else json.dumps(jwks).encode()
        return SimpleNamespace(returncode=0, stdout=output)

    monkeypatch.setattr(exporter, "run", run)
    monkeypatch.setenv("KBS_ENTERPRISE_PROJECT", "workspace-demo")
    exporter.export()
    assert json.loads(capsys.readouterr().out) == jwks
    output = tmp_path / "jwks.json"
    exporter.export(output)
    assert json.loads(output.read_text()) == jwks
    with pytest.raises(FileExistsError):
        exporter.export(output)
    assert "label=com.docker.compose.project=workspace-demo" in calls[0]
    assert "signing.pem" not in str(calls)
    assert "/.well-known/jwks.json" in str(calls)


def test_missing_stack_and_private_material_fail(exporter, monkeypatch, tmp_path):
    monkeypatch.setattr(exporter, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=b""))
    output = tmp_path / "jwks.json"
    with pytest.raises(ValueError, match="not running"):
        exporter.export(output)
    assert not output.exists()
    jwks = synthetic_jwks()
    jwks["keys"][0]["d"] = "synthetic-rejected"
    with pytest.raises(ValueError, match="invalid public"):
        exporter.public_jwks(json.dumps(jwks))


def test_cli_dispatch_is_read_only(tmp_path):
    import shutil
    root = tmp_path / "compose"
    (root / "swarm/enterprise").mkdir(parents=True)
    shutil.copyfile(ENTERPRISE.parents[1] / "kbsuite.sh", root / "kbsuite.sh")
    (root / "swarm/enterprise/trust_jwks.py").write_text("import sys; print('|'.join(sys.argv[1:]))\n")
    (root / "kbsuite.sh").chmod(0o700)
    import os
    env = {**os.environ, "KBS_SECRETS_DIR": str(tmp_path / "settings"), "PYTHON": sys.executable}
    result = subprocess.run(  # NOSONAR(S4721) Fixed copied entry point with synthetic paths.
        [str(root / "kbsuite.sh"), "trust-jwks", "public.json"],
        env=env, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == "public.json"
    assert not (tmp_path / "settings").exists()


def test_user_web_fingerprint_tracks_nginx_hunks(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ENTERPRISE))
    import enterprise_images

    monkeypatch.setattr(enterprise_images, "HERE", tmp_path)
    monkeypatch.setattr(enterprise_images, "digest_files", lambda inputs: "synthetic-other-inputs")
    patches = tmp_path / "patches/swarm"
    patches.mkdir(parents=True)
    patch = patches / "0018-mcp-delegated-identity.patch"
    patch.write_text("diff --git a/jiuwenswarm/trust/runtime.py b/jiuwenswarm/trust/runtime.py\n+backend\n")
    before = enterprise_images.fingerprint("user-web")
    patch.write_text(f"{patch.read_text()}diff --git a/docker/jiuwenswarm-ee/web.nginx.conf.template "
                     "b/docker/jiuwenswarm-ee/web.nginx.conf.template\n+public-keys\n")
    assert enterprise_images.fingerprint("user-web") != before
