"""Export only the running enterprise stack's public verification keys."""

import json
import logging
import os
from pathlib import Path
import sys

from enterprise_cli import executable, run


# Read the public HTTP endpoint, never the signing key volume.
FETCH = """import json, os, urllib.request
port = int(os.environ.get('FRONTEND_PORT', '8780'))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open('http://127.0.0.1:%d/.well-known/jwks.json' % port, timeout=10) as response:
    print(json.dumps(json.load(response)))
"""


def public_jwks(payload):
    """Fail closed and emit an explicit public OKP projection."""
    data = json.loads(payload)
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list) or not keys:
        raise ValueError("The running stack returned no public verification keys")
    result = []
    for key in keys:
        if not isinstance(key, dict) or key.get("kty") != "OKP" or key.get("crv") != "Ed25519":
            raise ValueError("The running stack returned an unexpected verification key")
        if "d" in key or not all(isinstance(key.get(k), str) and key[k] for k in ("x", "kid")):
            raise ValueError("The running stack returned an invalid public JWKS")
        result.append({k: key[k] for k in ("kty", "crv", "x", "kid", "alg", "use") if k in key})
    return json.dumps({"keys": result}, ensure_ascii=True, indent=2) + "\n"


def export(output=None):
    docker = str(executable("docker.exe" if os.name == "nt" else "docker"))
    project = os.environ.get("KBS_ENTERPRISE_PROJECT", "jiuwenswarm-enterprise")
    result = run(  # NOSONAR(S4721) Resolved Docker, fixed read-only command with label filters.
                 docker, "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
                 "--filter", "label=com.docker.compose.service=web-server", capture=True, check=False, timeout=15)
    ids = result.stdout.decode().split() if result.returncode == 0 else []
    if len(ids) != 1:
        raise ValueError("Enterprise stack is not running or web-server is not uniquely available")
    result = run(  # NOSONAR(S4721) Fixed public-key fetch code; container selected by exact Compose labels.
                 docker, "exec", ids[0], "python", "-c", FETCH, capture=True, check=False, timeout=15)
    if result.returncode:
        raise ValueError("Cannot read JWKS from the running enterprise web-server")
    content = public_jwks(result.stdout)
    if output is None:
        # Emit the JSON document unchanged on stdout for shell capture.
        stdout = logging.Logger("enterprise.trust_jwks.output", level=logging.INFO)
        handler = logging.StreamHandler(sys.stdout)
        handler.terminator = ""
        stdout.addHandler(handler)
        stdout.info("%s", content)
    else:
        # Do not overwrite an existing file, including a symlink or a device.
        with Path(output).open("x", encoding="utf-8") as stream:
            stream.write(content)


def main():
    if len(sys.argv) > 2:
        raise ValueError("Usage: ./kbsuite.sh trust-jwks [output-file]")
    export(sys.argv[1] if len(sys.argv) == 2 else None)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        error = logging.Logger("enterprise.trust_jwks.error", level=logging.INFO)
        error.addHandler(logging.StreamHandler(sys.stderr))
        error.info("%s", exc)
        sys.exit(1)
