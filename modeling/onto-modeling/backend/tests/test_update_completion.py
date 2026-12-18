"""Synthetic update runs: explicit empty completion and actionable waiting prompts."""
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.flow import activation, model, view
from app.services.session_host import command_tasks, exec_records, timeline, turns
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


def test_scenario_preflight_does_not_complete_an_update_and_can_run_after_review(env, monkeypatch):
    _, workspaces, _, project_id, root = env
    _modeled(root)
    _upload(workspaces, project_id)
    flow = model.load_for(root)
    flow['commands']['scenario-builder-build'] = {'node': 'core.update', 'lock_waits': ['confirm']}
    task = command_tasks.create(project_id, origin={'page': 'workbench', 'label': '工作台'},
                                title='场景构建', conversation_id='default', command='/scenario-builder-build')
    record = exec_records.start(project_id, 'default', root=root, flow=flow,
                                command='/scenario-builder-build', command_name='scenario-builder-build',
                                task_id=task['task_id'])
    session = SimpleNamespace(project_id=project_id, exec_id=record['id'], cwd=root, turn=timeline.Turn.new())
    turns.prepare_progress(session)
    session.turn.add_step(None, '检查本轮资料', state='done')
    session.turn.finish('done')
    group = session.turn.group()
    assert group['title'] == '场景构建预检' and '尚未执行增量更新' in group['desc']
    before = exec_records.head(root)
    stopped = exec_records.finish_turn(project_id, record['id'], root, flow=flow, wrap_up=True)
    command_tasks.on_exec(project_id, stopped)
    assert stopped['state'] == 'blocked' and stopped['outcome'] == 'not_updated'
    assert '验收' in stopped['outcome_reason']
    assert exec_records.view(stopped, root=root)['outcome'] == 'not_updated'
    assert command_tasks.get(project_id, task['task_id'])['state'] == 'failed'
    assert '尚未执行增量更新' in command_tasks.get(project_id, task['task_id'])['result']['summary']
    assert exec_records.head(root) == before and activation.materials_pending(root)
    assert exec_records.open_record(project_id, 'default') is None

    from app.services.packs import contracts
    review = contracts.for_project(root).load('research_review')
    reports = review.report_paths(root)
    inputs = {rel: review.file_revision(root / rel) for rel in reports + review.material_paths(root)}
    review.write_review(root, 'passed', inputs, [], [])
    from app.services.session_host import scenario_progress
    assert scenario_progress.prerequisite(root) == ''
    _upload(workspaces, project_id, 'additional_source.md')
    assert '旧回执失效' in scenario_progress.prerequisite(root)
    inputs = {rel: review.file_revision(root / rel) for rel in reports + review.material_paths(root)}
    review.write_review(root, 'passed', inputs, [], [])

    record = exec_records.start(project_id, 'default', root=root, flow=flow,
                                command='/scenario-builder-build', command_name='scenario-builder-build')
    session.exec_id = record['id']
    lock = root / '.ontology-state/lock-scenario-builder-build.json'
    session.turn = timeline.Turn.new('场景构建预检')
    session.turn.desc_prefix = '尚未执行增量更新'
    session.turn.add_step('precheck', '核对报告')
    lock.write_text(json.dumps({'phase': 'confirm'}))
    exec_records.observe_phase(project_id, record['id'], root)
    assert turns.prepare_progress(session) is None and session.turn.title == '场景构建预检'
    session.turn.close_step('precheck')
    sealed = turns.prepare_progress(session)
    assert sealed['group']['title'] == '场景构建预检'
    assert session.turn.title == '增量更新准备' and not session.turn.steps
    waiting = exec_records.finish_turn(project_id, record['id'], root, flow=flow, wrap_up=True, waiting_user=True)
    assert waiting['state'] == 'waiting' and waiting['outcome'] == 'not_updated'
    exec_records.continue_running(project_id, record['id'])
    lock.write_text(json.dumps({'phase': 'apply'}))
    exec_records.observe_phase(project_id, record['id'], root)
    turns.prepare_progress(session)
    assert session.turn.title == '增量更新'
    from tests.test_changesets import main_write
    main_write(root, 'ontology/object/object_a.md', '# 人工构造的合成对象\n')
    lock.unlink()
    completed = exec_records.finish_turn(project_id, record['id'], root, flow=flow, wrap_up=True)
    assert completed['state'] == 'done' and completed['outcome'] == 'applied'
    assert not activation.materials_pending(root)

    record = exec_records.start(project_id, 'default', root=root, flow=flow,
                                command='/scenario-builder-build', command_name='scenario-builder-build')
    turns._write_marker(root, record)
    lock.write_text(json.dumps({'phase': 'analyze'}))
    (root / '.ontology-state/update-plan.json').write_text('[]')
    helper_path = Path(__file__).resolve().parents[2] / 'assets/workspace-toolkit/scripts/state_helper.py'
    spec = importlib.util.spec_from_file_location('scenario_helper_test', helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    monkeypatch.chdir(root)
    assert helper._record_empty_update('scenario-builder-build')
    lock.unlink()
    empty = exec_records.finish_turn(project_id, record['id'], root, flow=flow, wrap_up=True)
    assert empty['state'] == 'done' and empty['outcome'] == 'no_changes'
    assert '无需改动' in empty['outcome_reason']
