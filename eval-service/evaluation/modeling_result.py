"""How modeling handled a run's optimization suggestions, written back after it published a new version.

A run's ``optimization`` starts when its report is first generated: runs of the evaluation wait for modeling
(``notified``), runs built from consumer feedback first wait for a package owner to confirm them. Modeling
reports a new release or a failure for the run whose suggestions it applied, or that it checked the problems
against its current version and found them gone (``resolved``, nothing published); a release is checked with
Hub before it is recorded. Recording never starts an evaluation: verifying the new version is a new run.
"""
import time
from urllib.parse import quote

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from .core import Failure

# States in which modeling may report a result; a later report replaces the earlier one, which goes to history.
REPORTABLE = ('notified', 'modeling_failed', 'modeling_done')
HISTORY = 10


DISPOSITION_TO_STATUS = {
    'applied': 'accepted',
    'rejected': 'rejected',
    'deferred': 'proposed',
    'resolved': 'adopted',
}


class ItemDisposition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    item_id: str = Field(min_length=1, max_length=64)
    disposition: Literal['applied', 'rejected', 'deferred', 'resolved']
    reason: str = Field(default='', max_length=2000)
    candidate_id: str | None = Field(default=None, max_length=128)
    change_units: list[str] = Field(default_factory=list, max_length=50)


class ModelingResult(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100, pattern=r'^[a-zA-Z0-9_-]+$')
    # resolved: the current version no longer has the problems; release_id, optional, is the version checked
    outcome: str = Field(pattern=r'^(done|failed|resolved)$')
    release_id: str = Field(default='', max_length=128, pattern=r'^(|[A-Za-z0-9_-]+)$')
    note: str = Field(default='', max_length=2000)
    items: list[ItemDisposition] | None = Field(default=None, max_length=200)


def applies(run):
    """Solver validations end in deterministic guidance: there are no suggestions for modeling to handle."""
    return run.get('run_type') != 'solver'


def initial(run):
    return 'awaiting_review' if run.get('origin') == 'consumer_feedback' else 'notified'


def state(store, jobs, owner, run):
    """The stored state, or for runs from before it was kept, ``notified`` once their report exists."""
    if not applies(run):
        return None
    value = store.optimization(run['id'])
    if value is None and run.get('origin') != 'consumer_feedback':
        meta = jobs.meta(owner, run['id'])
        if meta and meta.get('report') == 'ready':
            value = {'status': 'notified', 'updated_at': meta.get('generated_at')}
    return value


def started(store, owner, run, now=None):
    """Create the state when a run's report is first generated; an existing state is kept."""
    if not applies(run):
        return None
    return store.put_optimization(owner, run['id'], {'status': initial(run), 'updated_at': now or time.time()}, only_new=True)


def record(store, jobs, packages, owner, run, body, token, actor):
    """Validate a result modeling reported for the run and store it; returns the new state."""
    if not applies(run):
        raise Failure('not_applicable', '求解验证没有优化建议，不需要回写处理结果', 409)
    current = state(store, jobs, owner, run) or {}
    note = body.note.strip()
    release_id = body.release_id if body.outcome in ('done', 'resolved') else ''
    # A retried request is answered with what it recorded; a different result under the same ID is refused.
    items_dump = [i.model_dump() for i in body.items] if body.items is not None else None
    for earlier in [current.get('result') or {}, *(current.get('history') or [])]:
        if earlier.get('request_id') == body.request_id:
            if (earlier.get('outcome'), earlier.get('release_id', ''), earlier.get('note', ''), earlier.get('items')) != (body.outcome, release_id, note, items_dump):
                raise Failure('request_conflict', '同一请求标识对应不同输入', 409)
            return current
    if current.get('status') not in REPORTABLE:
        raise Failure('invalid_state', '这一轮的优化建议还未交给建模，不能回写处理结果', 409)
    entry = dict(outcome=body.outcome, note=note, request_id=body.request_id, **({'items': items_dump} if items_dump is not None else {}))
    if body.outcome == 'done':
        if not release_id:
            raise Failure('release_required', '处理完成时需要提供新版本 release_id', 422)
        evaluated = {(run.get(key) or {}).get('release_id') for key in ('base_ref', 'package_ref')}
        if release_id in evaluated:
            raise Failure('same_release', '回写的版本就是被评测的版本，请提供修改后发布的新版本', 422)
    if release_id:
        # 已解决时的核对版本可以就是被评测的版本：没有改动，也就没有新版本
        package = (run.get('base_ref') or run.get('package_ref') or {}).get('ontology_id', '')
        try:
            receipt = packages.call('GET', f"/api/packages/{quote(package, safe='')}/releases/{quote(release_id, safe='')}", token)
        except Failure as exc:
            if exc.status in (404, 410):
                raise Failure('release_not_found', 'Hub 上没有这个知识包版本', 422) from exc
            raise
        if receipt.get('ontology_id') != package or receipt.get('release_id') != release_id:
            raise Failure('release_not_found', 'Hub 上没有这个知识包版本', 422)
        entry.update(release_id=release_id, version=str(receipt.get('version') or '')[:64])
    # Validate ownership of every referenced suggestion item before committing state (A.9 security check).
    package = (run.get('base_ref') or run.get('package_ref') or {}).get('ontology_id', '')
    meta = jobs.meta(owner, run['id']) or {}
    allowed_run_ids = {run['id']} | {
        r['run_id'] for r in ((meta.get('carryover') or {}).get('rounds') or []) if isinstance(r, dict) and r.get('run_id')
    }
    for item in items_dump or ():
        existing_item = store.get_suggestion_item(item['item_id'])
        unauthorized_item = (
            not existing_item
            or existing_item.get('run_id') not in allowed_run_ids
            or existing_item.get('owner') != owner
        )
        wrong_package = bool(package and existing_item and existing_item.get('ontology_id') != package)
        if unauthorized_item or wrong_package:
            raise Failure('item_not_found', f"建议条目 {item['item_id']} 不属于当前轮次或无权修改", 403, 'authorization')

    now = time.time()
    entry.update(reported_by=actor, reported_at=now)
    history = ([current['result']] if current.get('result') else []) + list(current.get('history') or [])
    value = {**current, 'status': 'modeling_failed' if body.outcome == 'failed' else 'modeling_done', 'updated_at': now,
             'result': entry, 'history': history[:HISTORY]}
    store.put_optimization(owner, run['id'], value)
    for item in items_dump or ():
        mapped_status = DISPOSITION_TO_STATUS[item['disposition']]
        store.update_suggestion_item(
            item['item_id'],
            status=mapped_status,
            disposition=item['disposition'],
            candidate_id=item.get('candidate_id') or None,
        )
    return value


def public(value):
    """The state shown to users and modeling: who reported is a subject digest and stays internal."""
    if not value:
        return None
    hidden = ('reported_by', 'request_id')
    shown = {key: item for key, item in value.items() if key not in ('confirmed_by',)}
    if shown.get('result'):
        shown['result'] = {key: item for key, item in shown['result'].items() if key not in hidden}
    shown['history'] = [{key: item for key, item in entry.items() if key not in hidden} for entry in value.get('history') or []]
    return shown

