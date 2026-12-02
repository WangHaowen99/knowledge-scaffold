"""Synthetic update runs: explicit empty completion and actionable waiting prompts."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

from app.services.flow import activation, model, view
from app.services.session_host import exec_records, turns
from tests.test_update_on_new_materials import env, _modeled, _upload  # noqa: F401


@pytest.mark.parametrize('phase,expected', [
    ('reference', '这次增量更新依据什么'),
    ('reference_path', '作为更新依据吗'),
    ('confirm', '重新展示待确认的内容'),
])
def test_waiting_update_has_a_question_even_without_assistant_text(env, phase, expected):
    _, _, _, project_id, root = env
    record = exec_records.start(project_id, 'default', root=root, flow=model.load_for(root),
                                command='/ontology-update', command_name='update')
    (root / '.ontology-state').mkdir(exist_ok=True)
    (root / '.ontology-state/lock-update.json').write_text(json.dumps({'phase': phase}))
    exec_records.finish_turn(project_id, record['id'], root)
    suggestion = view.build(root, conversation_id='default')['suggestions']
    assert expected in suggestion['note']
    assert '上面的问题' not in suggestion['note']
    assert suggestion['primary'] is None


@pytest.mark.parametrize('case', ['valid', 'stale', 'nonempty', 'cancel', 'failed'])
def test_empty_update_completion_is_bound_to_current_successful_run(env, monkeypatch, case):
    _, workspaces, _, project_id, root = env
    _modeled(root)
    _upload(workspaces, project_id)
    flow = model.load_for(root)
    record = exec_records.start(project_id, 'default', root=root, flow=flow,
                                command='/ontology-update', command_name='update')
    turns._write_marker(root, record)
    state = root / '.ontology-state'
    state.mkdir(exist_ok=True)
    lock = state / 'lock-update.json'
    lock.write_text(json.dumps({'phase': 'confirm' if case == 'cancel' else 'analyze'}))
    plan = state / 'update-plan.json'
    plan.write_text(json.dumps([{'file': 'ontology/object/object_a.md'}] if case == 'nonempty' else []))
    helper_path = Path(__file__).resolve().parents[2] / 'assets/workspace-toolkit/scripts/state_helper.py'
    spec = importlib.util.spec_from_file_location('update_helper_test', helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    monkeypatch.chdir(root)
    if case == 'stale':
        os.utime(plan, (1, 1))
    accepted = helper._record_empty_update()
    assert accepted == (case in ('valid', 'failed'))
    if case == 'stale':
        (state / 'update-no-changes.json').write_text(json.dumps({'exec_id': 'ex-old'}))
    lock.unlink()
    result = exec_records.finish_turn(project_id, record['id'], root, flow=flow, wrap_up=case != 'failed')
    assert (result.get('outcome') == 'no_changes') == (case == 'valid')
    assert activation.materials_pending(root) == (case != 'valid')
