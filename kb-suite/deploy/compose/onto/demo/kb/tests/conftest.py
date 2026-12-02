"""Fixtures: the build module (loaded under its own name, demo/package has a build.py too) and the font."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

KB_DIR = Path(__file__).resolve().parents[1]
if str(KB_DIR) not in sys.path:
    sys.path.append(str(KB_DIR))


def _load_build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("demo_kb_build", KB_DIR / "build.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def kb_build() -> ModuleType:
    return sys.modules.get("demo_kb_build") or _load_build()


@pytest.fixture(scope="session")
def font_path(kb_build: ModuleType) -> Path:
    try:
        found = kb_build.find_font()
    except kb_build.BuildError as exc:
        pytest.skip(f"no font to build with: {exc}")
    return found
