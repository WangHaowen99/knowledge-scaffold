"""Resolve deployment tools and execute argument vectors without a command shell."""

import os
from pathlib import Path
import shutil
import subprocess


def executable(name: str) -> Path:
    path = shutil.which(name)
    if not path:
        raise FileNotFoundError(f"Required executable not found: {name}")
    return Path(path).resolve(strict=True)


def run(program: str, *arguments: str, cwd: Path | None = None, check: bool = True,
        capture: bool = False, data: bytes | None = None, env=None, timeout=None) -> subprocess.CompletedProcess:
    path = Path(program)
    if not path.is_absolute() or (os.name == "nt" and path.suffix.lower() != ".exe"):
        raise ValueError("Expected an absolute path to a native executable")
    return subprocess.run(  # NOSONAR(S4721): resolved executable and explicit argv; no shell or batch launcher.
        [program, *arguments], cwd=cwd, shell=False, check=check, input=data, env=env, timeout=timeout,
        stdout=subprocess.PIPE if capture else None, stderr=subprocess.PIPE if not check else None,
    )
