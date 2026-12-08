"""Standalone staged dependency guard, injected by the platform."""

from __future__ import annotations

import logging
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath


def _output(message, *, stream=None):
    """Keep the CLI protocol independent of the application's root logger."""
    output = logging.Logger(__name__ + '.cli', logging.INFO)
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    output.addHandler(handler)
    try:
        output.info('%s', message)
    finally:
        output.removeHandler(handler)
        handler.close()


def _git_executable():
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise OSError("Git executable is unavailable")
    return executable


def _git_environment():
    # Ignore inherited repository/config overrides; this guard checks cwd only.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in ("LD_PRELOAD", "LD_LIBRARY_PATH")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1",
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false")
    return env


def blob(root, rev, rel):
    path = PurePosixPath(rel)
    if rev not in ("HEAD", "") or path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid dependency blob")
    if str(path) != rel or "\\" in rel or "\0" in rel:
        raise ValueError("Invalid dependency blob path")
    result = subprocess.run([_git_executable(), "--literal-pathspecs", "cat-file", "blob", f"{rev}:{rel}"],
                            cwd=root, env=_git_environment(), capture_output=True, timeout=30, shell=False)
    return result.stdout if result.returncode == 0 else None


def check(root):
    # The assistant copy's protected state is an immutable baseline; .onto changes
    # are already blocked by the pre-commit platform guard.
    try:
        listing = subprocess.run([_git_executable(), "ls-tree", "--name-only", "-z", "HEAD", "--", ".onto/deps.lock"],
                                 cwd=root, env=_git_environment(), capture_output=True, check=True,
                                 timeout=30, shell=False).stdout
        if not listing:
            return []
        payload = blob(root, "HEAD", ".onto/deps.lock")
        if payload is None:
            raise ValueError("dependency lock is present but unreadable")
        lock = json.loads(payload)
        levels = json.loads((root / ".onto/run/dependency-protection.json").read_text())["levels"]
        import onto_metamodel as model

        staged = subprocess.run([_git_executable(), "diff", "--cached", "--name-only", "-z"], cwd=root,
                                env=_git_environment(), capture_output=True, check=True,
                                timeout=30, shell=False).stdout.decode().split("\0")
        errors = []
        for name in lock["deps"]:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
                raise ValueError("invalid dependency name")
            level = levels[name]
            if level not in ("readonly", "retain"):
                raise ValueError("invalid protection level")
            prefix = ".onto/base/" + name + "/"
            listing = subprocess.run([_git_executable(), "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", prefix],
                                     cwd=root, env=_git_environment(), capture_output=True, check=True,
                                     timeout=30, shell=False).stdout.decode().split("\0")
            for base_rel in listing:
                if not base_rel:
                    continue
                rel = "ontology/" + base_rel.removeprefix(prefix)
                if rel not in staged:
                    continue
                old, new = blob(root, "HEAD", base_rel), blob(root, "", rel)
                if new is None:
                    errors.append(rel + "：不能删除继承条目")
                elif old != new and level == "readonly" and not rel.startswith("ontology/object/"):
                    errors.append(rel + "：继承条目只读")
                elif rel.startswith("ontology/object/") and old != new:
                    key = model.decode_filename(Path(rel).stem)
                    before = model.parse_member_view(old.decode(), key)
                    after = model.parse_member_view(new.decode(), key)
                    if not before["valid"] or not after["valid"]:
                        errors.append(rel + "：无法唯一解析继承成员")
                    elif any(member not in after[group] for group in ("attributes", "relations")
                             for member in before[group]):
                        errors.append(rel + "：不能删除或改名继承成员")
                    elif level == "readonly" and (
                            before["body"] != after["body"] or any(before[group][member] != after[group][member]
                                for group in ("attributes", "relations") for member in before[group])):
                        errors.append(rel + "：不能修改继承定义")
        return errors
    except (OSError, ValueError, KeyError, ImportError, subprocess.SubprocessError):
        return ["无法核对继承成员，按拒绝处理"]


if __name__ == "__main__":
    errors = check(Path.cwd())
    if errors:
        _output("\n".join(errors[:50]))
        sys.exit(1)
