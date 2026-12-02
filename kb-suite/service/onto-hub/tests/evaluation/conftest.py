"""Fixtures of the evaluation tests; the fakes live in ``eval_harness`` and ``fake_eval_service``."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest_asyncio

sys.path.append(str(Path(__file__).parent))

from eval_harness import build, close  # noqa: E402


@pytest_asyncio.fixture
async def harness(tmp_path):
    value = await build(tmp_path)
    try:
        yield value
    finally:
        await close(value)
