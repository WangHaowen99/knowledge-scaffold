"""Standalone staged dependency guard, injected by the platform."""

from __future__ import annotations

import logging
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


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


def blob(root, rev, rel):
    result = subprocess.run([_git_executable(), "--literal-pathspecs", "cat-file", "blob", f"{rev}:{rel}"],
                            cwd=root, capture_output=True, timeout=30, shell=False)
    return result.stdout if result.returncode == 0 else None


def check(root):
    # The assistant copy's protected state is an immutable baseline; .onto changes
    # are already blocked by the pre-commit platform guard.
    payload = blob(root, "HEAD", ".onto/deps.lock")
    if not payload:
        return []
    try:
        lock = json.loads(payload)
        levels = json.loads((root / ".onto/run/dependency-protection.json").read_text())["levels"]
        import onto_metamodel as model

        staged = subprocess.run([_git_executable(), "diff", "--cached", "--name-only", "-z"], cwd=root,
                                capture_output=True, check=True, timeout=30, shell=False).stdout.decode().split("\0")
        errors = []
        for name in lock["deps"]:
            level = levels[name]
            if level not in ("readonly", "retain"):
                raise ValueError("invalid protection level")
            prefix = ".onto/base/" + name + "/"
            listing = subprocess.run([_git_executable(), "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", prefix],
                                     cwd=root, capture_output=True, check=True, timeout=30, shell=False).stdout.decode().split("\0")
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
