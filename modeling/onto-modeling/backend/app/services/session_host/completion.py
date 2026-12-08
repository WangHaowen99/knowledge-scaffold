"""Confirm extraction refreshes that checked existing artifacts without changing files."""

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

    spec = _EXTRACTIONS.get(record.get("command_name"))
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
