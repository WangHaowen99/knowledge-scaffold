"""Confirm verified refreshes that checked existing artifacts without changing files."""

import hashlib
import json
from pathlib import Path
import time

from . import exec_records


_EXTRACTIONS = {
    "extract-object": ("core.object", "objects", "objects"),
    "extract-operation": ("core.operation", "operations", "operation"),
}


def confirm_unchanged(manager, root: Path, flow: dict, record: dict) -> bool:
    """Only accept a fresh full verification for the unchanged inputs of a successful run."""
    from ...kernel.changesets import store, worktree
    from ..flow import model, state
    from ..packs import contracts

    if record.get("command_name") == "codegen":
        return _confirm_codegen(manager, root, flow, record)
    reconcile = record.get("command_name") == "reconcile-schema"
    spec = ("core.reconcile", "reconcile", "reconcile") if reconcile else _EXTRACTIONS.get(record.get("command_name"))
    incomplete = spec is None or record.get('state') != 'done' or record.get('run_id')
    if (incomplete or record.get('no_change_confirmation') or (record.get('saved') or {}).get('files') != 0):
        return False
    node_id, kind, phase = spec
    root = Path(root)
    main = worktree.main_root(root)
    node = next((item for item in flow.get("nodes") or [] if item["id"] == node_id), None)
    recorded_node = record.get("node") or {}
    missing_node = main is None or main.name != record.get('project_id') or node is None
    wrong_node = missing_node or recorded_node.get('id') != node_id or recorded_node.get('version') != node.get('version', '')
    if (wrong_node or ((flow.get('commands') or {}).get(record['command_name']) or {}).get('node') != node_id):
        return False
    started, ended = record.get("started_at"), record.get("ended_at")
    if not isinstance(started, (int, float)) or not isinstance(ended, (int, float)) or ended < started:
        return False
    with manager._project_lock(main.name):
        if store.current(main) is not None or worktree.dirty(root) or worktree.dirty(main):
            return False
        tree = exec_records._git(root, "rev-parse", "HEAD^{tree}").strip()
        if not tree or tree != exec_records._git(main, "rev-parse", "HEAD^{tree}").strip():
            return False
        if not record.get("input_fingerprint") or record["input_fingerprint"] != exec_records.input_fingerprint(
                main, flow, node_id):
            return False
        if not model.flow_state(main).node_hits(flow, main).get(node_id):
            return False
        # status_only never reruns a checker to manufacture completion evidence.
        if reconcile:
            review = _reconcile_receipt(root, main, record)
            checked = review.get("checked_at")
        else:
            verifier = contracts.module_for(main, "verify_artifacts")
            review = verifier.verify(root, kind, status_only=True)
            if getattr(verifier, "EXEC_RECEIPT_VERSION", 0) >= 1:
                run = review.get("extraction_run")
                if not isinstance(run, dict) or run.get("id") != record["id"]:
                    return False
                checked = run.get("verified_at")
            else:
                if phase not in (record.get("phases_seen") or []):
                    return False
                checked = review.get("verified_at", review.get("checked_at"))
        if (review.get("status") != "passed" or not isinstance(checked, (int, float))
                or not started <= checked <= ended):
            return False
        state.confirm(main, flow, [node_id])
        exec_records.update(main.name, record["id"], no_change_confirmation={
            "node": node_id, "at": time.time(), "receipt": review.get("receipt"),
        })
        return True


def _confirm_codegen(manager, root: Path, flow: dict, record: dict) -> bool:
    from ...kernel.changesets import store, worktree
    from ..flow import state
    from ..packs import contracts

    if record.get("state") != "done" or record.get("run_id") or record.get("no_change_confirmation"):
        return False
    root = Path(root)
    main = worktree.main_root(root)
    node = next((n for n in flow.get("nodes") or [] if n["id"] == "codegen.codegen"), None)
    if main is None or main.name != record.get("project_id") or node is None:
        return False
    if (record.get("node") or {}).get("id") != node["id"] or (record.get("node") or {}).get("version") != node.get("version", ""):
        return False
    with manager._project_lock(main.name):
        if store.current(main) is not None or worktree.dirty(root) or worktree.dirty(main):
            return False
        if worktree.tree_of(root, "HEAD") != worktree.tree_of(main, "HEAD"):
            return False
        if record.get("input_fingerprint") != exec_records.input_fingerprint(main, flow, node["id"]):
            return False
        inputs = contracts.default().load("script_inputs")
        now = inputs.snapshot(main)
        if not record.get("script_input_signature") or inputs.signature(now) != record["script_input_signature"]:
            return False
        saved = state.load(main)["nodes"].get(node["id"])
        before = inputs.baseline(main, saved) if saved else None
        if now is None or before is None:
            return False
        paths = inputs.changed(before, now)
        if not paths:
            return False
        verifier = contracts.module_for(main, "script_verify")
        receipts = verifier.load_records(root)
        checked = []
        for path in paths:
            if path not in now:
                return False
            receipt = receipts.get(path) or {}
            run = receipt.get("execution") or {}
            at = run.get("verified_at")
            if run.get("id") != record["id"] or not isinstance(at, (int, float)):
                return False
            if not record["started_at"] <= at <= record["ended_at"] or verifier.verification_problem(root, root / path):
                return False
            checked.append(path)
        state.confirm(main, flow, [node["id"]], paths=checked)
        exec_records.update(main.name, record["id"], no_change_confirmation={
            "node": node["id"], "at": time.time(), "receipt": str(verifier.RECORD_FILE)})
        return True


def _reconcile_receipt(root: Path, main: Path, record: dict) -> dict:
    """Read evidence only: never rerun the reconciliation to manufacture completion."""
    from .. import schema_reconcile

    rel = ".ontology-state/schema-reconcile-execution.json"
    path = root / rel
    report = root / schema_reconcile.RESULT_REL
    if path.is_symlink() or report.is_symlink():
        return {}
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
        data = report.read_bytes()
        main_data = (main / schema_reconcile.RESULT_REL).read_bytes()
    except (OSError, ValueError):
        return {}
    if not isinstance(receipt, dict) or receipt.get("version") != 1:
        return {}
    if receipt.get("exec_id") != record["id"] or receipt.get("node") != "core.reconcile":
        return {}
    if receipt.get("report_sha256") != hashlib.sha256(data).hexdigest() or data != main_data:
        return {}
    engine = schema_reconcile.module(main)
    if (not receipt.get("fingerprint") or receipt["fingerprint"] != schema_reconcile._call(engine, "fingerprint", root)
            or receipt["fingerprint"] != schema_reconcile._call(engine, "fingerprint", main)):
        return {}
    return {"status": "passed", "checked_at": receipt.get("checked_at"), "receipt": rel}
