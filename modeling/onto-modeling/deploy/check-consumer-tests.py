"""Validate the paired Consumer checkout before running Modeling backend tests."""

import argparse
import importlib
from importlib import metadata
import json
import logging
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys


logger = logging.getLogger(__name__)


def git(root, *arguments):
    executable = shutil.which("git")
    if executable is None:
        raise FileNotFoundError("Git is required for Consumer checkout validation")
    # Only internal Git subcommands are passed as argv; no shell parses checkout paths.
    return subprocess.check_output(  # NOSONAR(S4721): resolved executable, internal argv, shell disabled
        [executable, "-C", str(root), *arguments], text=True, timeout=30, shell=False,
    ).strip()


def check_checkout():
    backend = Path(os.environ["CONSUMER_TEST_BACKEND"]).resolve(strict=True)
    revision = os.environ.get("CONSUMER_TEST_REVISION", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("CONSUMER_TEST_REVISION must be the paired Consumer full commit SHA")
    root = Path(git(backend, "rev-parse", "--show-toplevel")).resolve()
    if backend != root / "common/knowledge-scaffold/consumer/backend":
        raise ValueError("CONSUMER_TEST_BACKEND must point into the paired agent-solution checkout")
    actual = git(root, "rev-parse", "HEAD")
    if actual != revision:
        raise ValueError(f"Consumer revision mismatch: expected {revision}, actual {actual}")
    dirty = bool(git(root, "status", "--porcelain", "--untracked-files=all"))
    local_only = os.environ.get("CONSUMER_TEST_ALLOW_DIRTY", "0") == "1"
    if dirty and not local_only:
        raise ValueError("Consumer checkout is dirty; CONSUMER_TEST_ALLOW_DIRTY=1 is for local development only")
    for relative in (
        "ontology/operation_execution.py", "agent/direct_execution/service.py",
        "agent/script_execution/process.py", "requirements.txt",
    ):
        if not (backend / relative).is_file():
            raise ValueError(f"Missing paired Consumer source: {relative}")
    return {
        "consumer_backend": str(backend), "consumer_revision": actual,
        "consumer_dirty": dirty, "release_evidence": not local_only,
    }


def check_imports():
    modeling_backend = Path(__file__).resolve().parents[1] / "backend"
    sys.path.append(str(modeling_backend))
    # Use exactly the same scoped loader as the cross-repository tests, including plugins.
    namespace = runpy.run_path(str(modeling_backend / "tests/test_deterministic_contract.py"))
    with namespace["consumer_modules"]():
        module = importlib.import_module("ontology.operation_execution")
        if "answer_field" not in module.DeterministicOperationSpec.__dataclass_fields__:
            raise ValueError("Paired Consumer does not support the answer_field contract")
        importlib.import_module("agent.direct_execution.service")
        importlib.import_module("agent.script_execution.process")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = {"ready": False, "python": sys.executable, "python_version": sys.version}
    try:
        report.update(check_checkout())
        check_imports()
        report["dependencies"] = {
            dist.metadata["Name"]: dist.version for dist in metadata.distributions()
            if dist.metadata.get("Name")
        }
        report["ready"] = True
    except (KeyError, ValueError, OSError, ImportError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
        logger.error("Consumer test preflight failed: %s", exc)
        logger.error("See deploy/cross-repo-tests.md for checkout and dependency setup.")
    finally:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not report["ready"]:
        return 2
    label = "release candidate" if report.get("release_evidence", False) else "LOCAL ONLY; not release evidence"
    revision = report.get("consumer_revision", "unknown")
    logger.info("Consumer test preflight: %s (%s)", revision, label)
    return 0


if __name__ == "__main__":
    # Standalone CI CLI: fixed INFO level/format, stderr only, no files or external log configuration.
    logging.basicConfig(level=logging.INFO, format="%(message)s")  # NOSONAR(S4792): reviewed CLI stderr configuration
    raise SystemExit(main())
