"""Resolve upstream heads once, then build only the image groups whose inputs changed."""

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import enterprise_images as images
from enterprise_cli import executable, run


ROOT = images.COMPOSE
SERVICE = images.SUITE / "service"
JAVA = "common/agents/deepanalyze-java/"
SHARED = ("pom.xml", "common/agent-core-ext-java", "common/agent-runtime-ext-java")
TREES = {
    "deepanalyze-java": (*SHARED, *(JAVA + path for path in ("pom.xml", "engine", "scenarios", "DeepAnalyze/openapi"))),
    "loop-forest": (*SHARED, "common/agents/loop-forest"),
    "da-platform-knowledge": (JAVA + "DeepAnalyze",),
    "dap-postgres": (JAVA + "deploy/postgres",),
}
SOURCES = {"solution": "DA_SOLUTION", "core": "DA_CORE", "runtime": "DA_RUNTIME", "ojw-knora": "OJW_KNORA"}
ADAPTERS = ("weknora-adapter", "da-kb-adapter", "ojw-knora-adapter")
AUTHZ_ROLES = ("authz", "authz-admin")
GROUPS = {"build-da": ("deepanalyze-java",), "build-lf": ("loop-forest",),
          "build-dap": ("da-platform-knowledge", "dap-postgres"), "build-ojw": ("ojw-knora",),
          "build-gateway": ("kb-gateway", *ADAPTERS, *AUTHZ_ROLES),
          "build-enterprise": tuple(sorted(set(images.ROLES.values())))}


def _log():
    logger = logging.Logger("enterprise.build_plan", level=logging.INFO)
    logger.addHandler(logging.StreamHandler())
    return logger


def _elapsed(started):
    total = max(0, int(time.monotonic() - started))
    minutes, secs = divmod(total, 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def manual_digest():
    """Use the same offline renderer as the gateway image."""
    result = run(sys.executable, "-B", "-m", "kb_gateway.manual_bundle",
                 cwd=SERVICE / "kb-gateway", capture=True, timeout=30)
    value = result.stdout.decode().strip()
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Invalid manual digest")
    return value


def git(*args, timeout=20):
    result = run(str(executable("git")), *args, capture=True, check=False, timeout=timeout,
                 env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never"))
    if result.returncode:
        raise ValueError("Git source lookup failed")
    return result.stdout.decode().strip()


def solution_trees(cache, commit, url, preview):
    repo = cache / "solution.git"
    try:
        git("-C", str(repo), "cat-file", "-e", commit + "^{commit}")
    except ValueError:
        if preview:
            return dict.fromkeys(TREES, commit)  # conservative when tree objects are unavailable
        if not repo.exists():
            git("init", "--bare", str(repo))
        git("-C", str(repo), "fetch", "--depth=1", "--no-tags", "--", url, commit, timeout=600)
    return {role: digest(git("-C", str(repo), "ls-tree", commit, "--", *paths)) for role, paths in TREES.items()}


def offline_sources(path):
    """Read the upstream revisions and solution trees recorded by an offline bundle."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not {"solution", "core", "runtime"} <= set(data):
        raise ValueError("KBS_OFFLINE_SOURCES must record solution, core and runtime")
    solution = data["solution"]
    if not isinstance(solution.get("sha"), str) or not isinstance(solution.get("trees"), dict):
        raise ValueError("Offline solution record requires sha and trees")
    for name in TREES:
        if not isinstance(solution["trees"].get(name), str):
            raise ValueError(f"Offline solution record is missing trees for {name}")
    for name in ("core", "runtime"):
        if not isinstance(data[name].get("sha"), str):
            raise ValueError(f"Offline {name} record requires sha")
    return data


def sources(previous, preview, log, *, authz=False):
    """Don't advance an unavailable upstream, including when restarting offline."""
    offline = os.getenv("KBS_OFFLINE_SOURCES", "").strip()
    if offline:
        refs = offline_sources(offline)
        if not authz and "ojw-knora" not in refs:
            raise ValueError("Offline sources are missing ojw-knora")
        log.info("Offline sources: solution %s, core %s, runtime %s", refs["solution"]["sha"][:9],
                 refs["core"]["sha"][:9], refs["runtime"]["sha"][:9])
        return refs
    refs = {}
    items = [(name, prefix) for name, prefix in SOURCES.items() if not (authz and name == "ojw-knora")]
    log.info("[源码] 正在解析上游仓库版本（%s）...", ", ".join(name for name, _ in items))
    started = time.monotonic()
    for name, prefix in items:
        branch, url = os.environ[prefix + "_BRANCH"], os.environ[prefix + "_URL"]
        identity = digest([branch, url])
        pinned = os.getenv(prefix + "_REF") if name != "solution" else None
        old = previous.get(name, {})
        try:
            sha = pinned or git("ls-remote", "--exit-code", "--", url, "refs/heads/" + branch).split("\t")[0]
            if not re.fullmatch("[a-f0-9]{7,40}", sha):
                raise ValueError("Expected Git commit id")
            refs[name] = {"sha": sha, "origin": identity}
            if name == "solution":
                if sha == old.get("sha"):
                    refs[name]["trees"] = old["trees"]
                else:
                    cache = Path(os.environ["KBS_CACHE_PATH"])
                    if not preview:
                        log.info("[源码] 正在拉取并校验 solution 提交 %s ...", sha[:9])
                    trees = solution_trees(cache, sha, url, preview)
                    if preview and sha in trees.values():
                        log.warning("Solution is not cached; plan includes all potentially changed modules.")
                    refs[name]["trees"] = trees
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            if pinned or old.get("origin") != identity:
                raise ValueError(f"Cannot resolve {name}; check source branch, access and network") from exc
            log.warning("Cannot refresh %s; keeping its last successful revision.", name)
            refs[name] = old
    summary = ", ".join(f"{name}={entry.get('sha', '')[:9]}" for name, entry in refs.items())
    log.info("[源码] 上游版本解析完成（%s，用时 %s）。", summary, _elapsed(started))
    return refs


def _context_inputs(directory):
    """Collect all build-relevant entries under a service context, ignoring tests and docs."""
    ignored_top = {
        "tests", "docs", "tools", "openapi", "README.md", ".gitignore", ".dockerignore",
        ".git", "node_modules", "__pycache__", "dist", "build", ".pytest_cache",
        ".venv", "coverage", "target", ".mypy_cache", ".ruff_cache",
    }
    return [entry for entry in sorted(directory.iterdir()) if entry.name not in ignored_top]


def inputs(refs, *, authz=False, backends=None):
    selected = tuple(backends) if backends is not None else (("dap",) if authz else ())
    hashes = {role: images.fingerprint(role) for role in GROUPS["build-enterprise"]}
    local = {"deepanalyze-java": ("da/Dockerfile", "da/build.sh", "da/make_kb_spec.py"),
             "loop-forest": ("lf/Dockerfile", "lf/build.sh", SERVICE / "lf-service"),
             "dap-postgres": ("dap/Dockerfile.postgres",), "da-platform-knowledge": (),
             "ojw-knora": ("ojw",)}
    for role, paths in local.items():
        if authz and role == "ojw-knora":
            continue
        remote = refs["ojw-knora"]["sha"] if role == "ojw-knora" else refs["solution"]["trees"][role]
        shared = [refs[name]["sha"] for name in ("core", "runtime")] if role in ("deepanalyze-java", "loop-forest") else []
        hashes[role] = digest([remote, shared, images.digest_files([ROOT / path for path in paths])])
    for role in GROUPS["build-gateway"]:
        unused_adapter = authz and (role == "ojw-knora-adapter"
                                    or (role == "weknora-adapter" and "weknora" not in selected))
        if unused_adapter or (not authz and role in AUTHZ_ROLES):
            continue
        directory = images.SUITE.parent / "authz" if role == "authz" else SERVICE / role
        paths = _context_inputs(directory)
        if role in ADAPTERS:
            paths.extend(_context_inputs(SERVICE / "provider-kit"))
        hashes[role] = images.digest_files(paths)
    return hashes


def build_label_env(role, fingerprint):
    return f"KBS_BUILD_INPUT_{role.upper().replace('-', '_')}={fingerprint}"


def build(targets, refs, tag, spec, *, input_hashes=None):
    log = _log()
    env = dict(os.environ, KBS_BUILD_TAG=tag, ENTERPRISE_TAG=tag, KBGW_TAG=tag, OJW_TAG=tag, DA_IMAGE_TAG=tag,
               KBS_BUILD_SOLUTION=refs["solution"]["sha"], DA_CORE_REF=refs["core"]["sha"],
               DA_RUNTIME_REF=refs["runtime"]["sha"], OJW_KNORA_REF=refs.get("ojw-knora", {}).get("sha", ""),
               KBS_DA_SPEC_OUT=spec.as_posix(), KBS_SOURCE_CACHE=os.environ["KBS_CACHE_PATH"])
    if input_hashes:
        for role, value in input_hashes.items():
            key, _, val = build_label_env(role, value).partition("=")
            env[key] = val
    shell = str(executable(os.environ.get("KBS_BASH", "bash")))
    steps = []
    if "loop-forest" in targets and "deepanalyze-java" not in targets:
        steps.append(("build-da", ["deepanalyze-java (Maven 依赖)"], dict(env, KBS_DEPS_ONLY="1")))
    for command, roles in GROUPS.items():
        selected = sorted(set(roles) & targets)
        if selected:
            steps.append((command, selected, dict(env, KBS_BUILD_TARGETS=" ".join(selected))))
    total = len(steps)
    for index, (command, selected, step_env) in enumerate(steps, start=1):
        started = time.monotonic()
        log.info("[构建 %d/%d] 开始执行 %s（目标：%s）...", index, total, command, ", ".join(selected))
        run(  # NOSONAR(S4721) Fixed repository script and predefined build group command.
            shell, (ROOT / "kbsuite.sh").as_posix(), command, env=step_env, cwd=ROOT,
        )
        log.info("[构建 %d/%d] %s 完成（用时 %s）。", index, total, command, _elapsed(started))
