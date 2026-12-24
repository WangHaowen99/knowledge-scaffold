"""Identify images built from the checked enterprise sources and integration code."""

import hashlib
import json
import logging
import os
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
COMPOSE = HERE.parent.parent
SUITE = COMPOSE.parent.parent
LABEL = "org.workswarm.enterprise.inputs"
SERVICES = ("identity", "manager", "manager-web", "agentserver", "gateway", "web-server", "user-web")


def input_files(source):
    if source.is_file():
        yield source
        return
    if not source.is_dir():
        raise ValueError(f"Missing build input: {source}")
    ignored = {
        ".git", "node_modules", "__pycache__", "dist", "build", ".pytest_cache",
        ".venv", "coverage", "target", ".mypy_cache", ".ruff_cache",
    }
    for root, dirs, files in os.walk(source):
        dirs[:] = sorted(set(dirs) - ignored)
        for name in sorted(files):
            if not name.endswith((".pyc", ".log", ".tsbuildinfo")):
                yield Path(root) / name


ROLES = {'identity': 'management', 'manager': 'management', 'manager-web': 'manager-web',
         'agentserver': 'execution', 'gateway': 'execution', 'web-server': 'execution', 'user-web': 'user-web'}


def digest_files(inputs):
    digest = hashlib.sha256()
    for source in inputs:
        for file in input_files(source):
            root = SUITE if file.is_relative_to(SUITE) else SUITE.parent
            digest.update(file.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def fingerprint(role):
    """Hash only inputs copied or applied by this role's build."""
    inputs = [HERE / "native/Dockerfile", HERE / "pinned_sources.py"]
    patches = HERE / "patches"
    if role in ("management", "manager-web", "user-web"):
        inputs.append(HERE / "federation/login")
    if role in ("management", "manager-web"):
        inputs.extend([HERE / "dependencies/control-plane/BASE", HERE / "prepare_manager.py", patches / "manager"])
        inputs.extend([patches / "manager-web", patches / "identity-center", HERE / "federation/oauth_userinfo.py",
                       HERE / "federation/demo_idp.py", HERE / "federation/demo_login.html"])
    elif role == "user-web":
        inputs.extend([HERE / "Dockerfile.user-web", HERE / "build_frontend.py", patches / "swarm/BASE"])
        inputs.extend([HERE / "knowledge_ui", HERE / "desktop-routes.conf"])
        inputs.extend([HERE / "user-web-chat-stream.conf", HERE / "user-web-hub-oauth.conf"])
        inputs.extend(sorted(patches.glob("*frontend*.patch")))
        # build_frontend applies extension and User Web nginx hunks from the server series.
        extensions = []
        for patch in sorted((patches / "swarm").glob("*.patch")):
            for hunk in patch.read_bytes().split(b"diff --git "):
                if hunk.startswith((b"a/jiuwenswarm/extensions/", b"a/docker/jiuwenswarm-ee/web")):
                    extensions.append(hunk)
        return hashlib.sha256(digest_files(inputs).encode() + b"\0".join(extensions)).hexdigest()
    elif role == "execution":
        inputs.extend(patches / name for name in ("swarm", "agent-core", "agent-gateway", "plugins"))
        inputs.extend(p for p in sorted((HERE / "dependencies").iterdir()) if p.name != "control-plane")
        desktop_modules = (
            "desktop_mcp.py", "desktop_model.py", "enterprise_model_ticket.py", "desktop_extension_skill.py",
        )
        inputs.extend(SUITE / "desktop-enterprise/server" / module for module in desktop_modules)
        inputs.extend([HERE / "desktop_api.py", HERE / "Dockerfile.execution", HERE / "run-agentservers.sh",
                       HERE / "verify_runtime.py", HERE / "normalize_sources.py",
                       HERE / "migrate_plugins.py", SUITE / "harness/da-harness", SUITE / "harness/lf-harness",
                       SUITE / "swarm-kb-plugin/frontend", SUITE / "swarm-kb-plugin/plugin/kb-manager",
                       SUITE / "swarm-onto-plugin/experts/deepanalyze"])
    else:
        raise ValueError("Unknown enterprise image role")
    return digest_files(inputs)


def inspect_images(docker, run, services):
    refs = {}
    for name in SERVICES:
        ref = services.get(name, {}).get("image")
        if not ref:
            return {}
        refs[name] = ref
    names = sorted(set(refs.values()))
    result = run(docker, "image", "inspect", "--format", '{{json .Id}} {{json .Config.Labels}}',
                 "--", *names, capture=True, check=False)
    if result.returncode:
        return {}
    images = {}
    for name, line in zip(names, result.stdout.decode().splitlines(), strict=True):
        image_id, _, labels = line.partition(" ")
        metadata = json.loads(labels) or {}
        role = name.split(":")[0].split("/")[-1]
        if metadata.get(LABEL) != fingerprint(role) or metadata.get("org.workswarm.enterprise.role") != role:
            return {}
        images[name] = json.loads(image_id)
    # Strict zip above pairs every requested reference with one inspected ID.
    return {name: images.get(ref) for name, ref in refs.items()}


if __name__ == "__main__":
    # kbsuite.sh captures this label on stdout for docker build.
    output = logging.Logger("enterprise.images.output", level=logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info("%s=%s", LABEL, fingerprint(sys.argv[1]))
