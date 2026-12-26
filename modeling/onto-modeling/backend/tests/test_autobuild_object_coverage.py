"""Synthetic idle/interrupted handoff and actual runner completion checks."""

import json
from pathlib import Path

import pytest

from app.kernel.changesets import service as changesets
from app.services.autobuild import plan, store
from app.services.packs import contracts
from app.services.session_host import exec_records
from tests.autobuild_helpers import AutoEngine, ab, main_write, result, start, wait_state  # noqa: F401
from tests.test_changesets import obj
from tests.test_object_coverage import pin_research_contract
from tests.test_research_review import make_report, row


def _research(root):
    main_write(root, 'research/report.md',
               '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- |\n'
               '| ITEM-01 | item_a | 对象 |\n| ITEM-02 | item_b | 对象 |\n', 'test: synthetic research')
    review = contracts.default().load('research_review')
    review.write_review(root, 'passed', review.file_revisions(root, ['research/report.md']), [], [])


@pytest.mark.parametrize('previous_state', ['done', 'interrupted'])
def test_takeover_plans_pending_candidates_and_keeps_existing_object(ab, monkeypatch, previous_state):
    client, _manager, pid, root = ab
    _research(root)
    existing = obj('item_a', '保留这份已生成的合成描述')
    main_write(root, 'ontology/object/item_a.md', existing, 'test: partial extraction')
    record = exec_records.start(pid, 'default', root=root, flow=plan.flow(root),
                                command='/ontology-extract-object', command_name='extract-object')
    exec_records.update(pid, record['id'], state=previous_state)
    sent = []

    def script(self, text):
        sent.append(text)
        def complete(ctx):
            copy = Path(ctx.cwd)
            assert (copy / 'ontology/object/item_a.md').read_text(encoding='utf-8') == existing
            (copy / 'ontology/object/item_b.md').write_text(obj('item_b', '补齐合成对象'), encoding='utf-8')
            assert contracts.default().load('object_coverage').save(copy)['complete']
        return [complete, result()]

    monkeypatch.setattr(AutoEngine, '_script', script)
    run = start(client, pid, scope={'until_node': 'core.object'})
    wait_state(client, pid, run['run_id'], 'completed')
    actual = store.get(pid, run['run_id'])
    assert [unit['id'] for unit in actual['units']] == ['core.object']
    assert sent and sent[0].startswith('/ontology-extract-object')
    assert store.unit_info(actual, 'core.object')['state'] == 'done'
    assert (root / 'ontology/object/item_a.md').read_text(encoding='utf-8') == existing
    assert (root / 'ontology/object/item_b.md').is_file()
    assert contracts.default().load('object_coverage').status(root)['complete']


@pytest.mark.parametrize('until_node', ['core.object', 'core.operation'])
def test_model_ends_turn_but_pending_coverage_pauses_before_downstream(ab, monkeypatch, until_node):
    client, _manager, pid, root = ab
    _research(root)
    main_write(root, 'ontology/object/item_a.md', obj('item_a', '合成对象'), 'test: partial extraction')

    def script(self, _text):
        return [result()]  # Model reports completion without producing the remaining candidate.

    monkeypatch.setattr(AutoEngine, '_script', script)
    run = start(client, pid, scope={'until_node': until_node})
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage'
    assert AutoEngine.sent == ['/ontology-extract-object']
    actual = store.get(pid, run['run_id'])
    info = store.unit_info(actual, 'core.object')
    assert info['state'] == 'partial'
    assert info['steps']['core.object'] == 'partial'
    assert plan.node_states(root, plan.flow(root))['core.object'] != 'confirmed'
    units, _rows = plan.lay_out(root, plan.flow(root), actual['policy'])
    assert units[0]['id'] == 'core.object'


def test_paused_extraction_keeps_draft_and_resumes_objects_before_operations(ab, monkeypatch):
    client, _manager, pid, root = ab
    _research(root)
    existing = obj('item_a', '保留首次提取的合成对象')
    complete = False

    def script(self, text):
        if text.startswith('/ontology-extract-operation'):
            assert contracts.default().load('object_coverage').status(root)['complete']
            return [result()]

        def extract(ctx):
            copy = Path(ctx.cwd)
            first = copy / 'ontology/object/item_a.md'
            if complete:
                assert first.read_text(encoding='utf-8') == existing
                (copy / 'ontology/object/item_b.md').write_text(obj('item_b', '合成对象'), encoding='utf-8')
            else:
                first.write_text(existing, encoding='utf-8')
            assert contracts.default().load('object_coverage').save(copy)['complete'] == complete

        return [extract, result()]

    monkeypatch.setattr(AutoEngine, '_script', script)
    run = start(client, pid, scope={'until_node': 'core.operation'})
    wait_state(client, pid, run['run_id'], 'paused')
    draft = changesets.existing_copy(root)
    assert draft is not None and (draft / 'ontology/object/item_a.md').read_text(encoding='utf-8') == existing
    assert not (root / 'ontology/object/item_a.md').exists()
    assert AutoEngine.sent == ['/ontology-extract-object']

    resumed = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert resumed.status_code == 200, resumed.text
    wait_state(client, pid, run['run_id'], 'paused')
    assert AutoEngine.sent == ['/ontology-extract-object', '/ontology-extract-object']

    complete = True
    resumed = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert resumed.status_code == 200, resumed.text
    wait_state(client, pid, run['run_id'], 'completed')
    assert AutoEngine.sent == ['/ontology-extract-object'] * 3 + ['/ontology-extract-operation']
    assert store.unit_info(store.get(pid, run['run_id']), 'core.object')['state'] == 'done'
    assert (root / 'ontology/object/item_a.md').read_text(encoding='utf-8') == existing
    assert contracts.default().load('object_coverage').status(root)['complete']


@pytest.mark.parametrize('previous_state', ['running', 'partial', 'done'])
def test_old_multistep_run_rechecks_objects_before_dispatching_operations(ab, monkeypatch, previous_state):
    from tests.test_autobuild_old_runs import _paused_old_run

    client, _manager, pid, root = ab
    _research(root)
    main_write(root, 'ontology/object/item_a.md', obj('item_a', '合成对象'), 'test: partial extraction')
    monkeypatch.setattr(AutoEngine, '_script', lambda self, text: [result()])
    run = _paused_old_run(pid, root)
    store.update(pid, run['run_id'],
                 lambda record: store.unit_entry(record, 'all').update(state=previous_state))
    resumed = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert resumed.status_code == 200, resumed.text
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage'
    assert AutoEngine.sent == ['/ontology-extract-object']
    actual = store.get(pid, run['run_id'])
    assert store.unit_info(actual, 'all')['steps'] == {'object': 'partial', 'operation': 'queued'}


@pytest.mark.parametrize('action, expected', [('stop-at-safe-point', 'stopped'), ('convert-to-l2', 'converted')])
def test_coverage_pause_can_end_without_dispatching_operations(ab, monkeypatch, action, expected):
    client, _manager, pid, root = ab
    _research(root)

    def script(self, text):
        def extract(ctx):
            path = Path(ctx.cwd) / 'ontology/object/item_a.md'
            path.write_text(obj('item_a', '合成对象'), encoding='utf-8')
        return [extract, result()]

    monkeypatch.setattr(AutoEngine, '_script', script)
    run = start(client, pid, scope={'until_node': 'core.operation'})
    wait_state(client, pid, run['run_id'], 'paused')
    ended = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/{action}")
    assert ended.status_code == 200, ended.text
    wait_state(client, pid, run['run_id'], expected)
    assert AutoEngine.sent == ['/ontology-extract-object']
    assert (root / 'ontology/object/item_a.md').is_file()
    assert not contracts.default().load('object_coverage').status(root)['complete']


def complete_pinned_objects_and_resume(ab_env, monkeypatch, tmp_path, source=None):
    """Exercise the real runner while the project receipt uses a different checker version."""
    from tests.test_autobuild_old_runs import _paused_old_run

    client, manager, pid, root = ab_env
    _research(root)
    library = pin_research_contract(manager, pid, tmp_path, source=source)
    review = library.load('research_review')
    review.write_review(root, 'passed', review.file_revisions(root, ['research/report.md']), [], [])
    existing = obj('item_a', '保留旧版项目的合成对象')
    main_write(root, 'ontology/object/item_a.md', existing, 'test: pinned partial extraction')
    coverage = library.load('object_coverage')
    assert not coverage.save(root)['complete']
    completed = False

    def script(self, text):
        if text.startswith('/ontology-extract-object'):
            def extract(ctx):
                copy = Path(ctx.cwd)
                assert contracts.for_project(copy).load('research_review').CHECKER_VERSION == review.CHECKER_VERSION
                assert (copy / 'ontology/object/item_a.md').read_text(encoding='utf-8') == existing
                if completed:
                    (copy / 'ontology/object/item_b.md').write_text(obj('item_b', '补齐合成对象'), encoding='utf-8')
                assert contracts.for_project(copy).load('object_coverage').save(copy)['complete'] == completed
            return [extract, result()]
        assert text == '/ontology-extract-operation'
        assert coverage.status(root)['complete']
        return [result()]

    monkeypatch.setattr(AutoEngine, '_script', script)
    run = start(client, pid, scope={'until_node': 'core.operation'})
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage'
    assert AutoEngine.sent == ['/ontology-extract-object']
    completed = True
    resumed = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert resumed.status_code == 200, resumed.text
    done = wait_state(client, pid, run['run_id'], 'completed', 'paused')
    assert done['state'] == 'completed', done.get('pause_reason')
    assert AutoEngine.sent == ['/ontology-extract-object'] * 2 + ['/ontology-extract-operation']
    assert coverage.status(root)['complete']
    assert contracts.default().load('research_review').review_status(root)['reason'] == 'checker_upgraded'

    # A pre-upgrade run with objects already complete resumes at operations, not extraction.
    old = _paused_old_run(pid, root)
    store.update(pid, old['run_id'], lambda record: record.update(units=record['units'][:1]))
    AutoEngine.sent.clear()
    resumed = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{old['run_id']}/resume")
    assert resumed.status_code == 200, resumed.text
    done = wait_state(client, pid, old['run_id'], 'completed', 'paused')
    assert done['state'] == 'completed', done.get('pause_reason')
    assert AutoEngine.sent == ['/ontology-extract-operation']
    assert (root / 'ontology/object/item_a.md').read_text(encoding='utf-8') == existing


def test_pinned_objects_finish_before_operations_and_old_completed_steps_are_not_repeated(ab, monkeypatch, tmp_path):
    complete_pinned_objects_and_resume(ab, monkeypatch, tmp_path)


def _migration_inputs(root, *, partial=False, missing_material=False):
    """Synthetic legacy project with real checker inputs but no migrated receipt."""
    from app.services.workspace import _git

    files = {
        'research/report.md': make_report([
            row('ITEM-01', 'RULE-01', name='item_a'),
            row('ITEM-02', 'RULE-02', '订单表.AMOUNT', name='item_b'),
        ]),
        'resource/others/订单表.csv': 'ORDER_ID,AMOUNT\n1,2\n',
        'resource/materials.json': json.dumps({
            'resource/others/订单表.csv': {'purpose': 'schema', 'reading_mode': 'full'},
        }),
        'ontology/object/item_a.md': obj('item_a', '保留的合成对象'),
    }
    if not missing_material:
        files['resource/others/说明.md'] = (
            '合成来源\n\n| 业务项 | 规则 |\n| --- | --- |\n'
            '| ITEM-01 | RULE-01 |\n| ITEM-02 | RULE-02 |\n')
    if not partial:
        files['ontology/object/item_b.md'] = obj('item_b', '保留的合成对象')
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-m', 'test: synthetic legacy project')


def test_autobuild_recovers_existing_objects_without_dispatching_extraction(ab):
    client, _manager, pid, root = ab
    _migration_inputs(root)
    existing = (root / 'ontology/object/item_a.md').read_bytes()
    run = start(client, pid, scope={'until_node': 'core.object'})
    ended = wait_state(client, pid, run['run_id'], 'completed', 'paused')
    assert ended['state'] == 'completed', ended.get('pause_reason')
    assert AutoEngine.sent == []
    assert contracts.for_project(root).load('object_coverage').status(root)['complete']
    assert (root / 'ontology/object/item_a.md').read_bytes() == existing
    assert store.unit_info(store.get(pid, run['run_id']), 'core.object')['state'] == 'done'


def test_autobuild_recovery_dispatches_only_confirmed_missing_objects(ab, monkeypatch):
    client, _manager, pid, root = ab
    _migration_inputs(root, partial=True)
    existing = (root / 'ontology/object/item_a.md').read_bytes()

    def script(self, text):
        assert text == '/ontology-extract-object'

        def complete(ctx):
            copy = Path(ctx.cwd)
            coverage = contracts.for_project(copy).load('object_coverage')
            current = coverage.summary(coverage.status(copy))
            assert current['missing'] == 1 and current['unverified'] == 0
            assert (copy / 'ontology/object/item_a.md').read_bytes() == existing
            (copy / 'ontology/object/item_b.md').write_text(obj('item_b', '合成补缺'), encoding='utf-8')
            assert coverage.save(copy)['complete']

        return [complete, result()]

    monkeypatch.setattr(AutoEngine, '_script', script)
    run = start(client, pid, scope={'until_node': 'core.object'})
    ended = wait_state(client, pid, run['run_id'], 'completed', 'paused')
    assert ended['state'] == 'completed', ended.get('pause_reason')
    assert AutoEngine.sent == ['/ontology-extract-object']
    assert (root / 'ontology/object/item_a.md').read_bytes() == existing


def test_autobuild_unverifiable_source_pauses_without_repeated_model_dispatch(ab):
    client, _manager, pid, root = ab
    _migration_inputs(root, missing_material=True)
    run = start(client, pid, scope={'until_node': 'core.operation'})
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage_recovery'
    draft = changesets.existing_copy(root)
    receipt = draft / '.ontology-state/research-review.json'
    evidence = receipt.read_bytes(), receipt.stat().st_mtime_ns
    response = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert response.status_code == 200, response.text
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage_recovery'
    assert AutoEngine.sent == []
    assert (receipt.read_bytes(), receipt.stat().st_mtime_ns) == evidence
    assert not contracts.for_project(root).load('object_coverage').status(root)['complete']


def test_autobuild_unverifiable_mapping_pauses_until_explicit_confirmation(ab):
    client, _manager, pid, root = ab
    _migration_inputs(root)
    coverage = contracts.for_project(root).load('object_coverage')
    assert coverage.recover(root)['complete']
    mapping = {'status': 'resolved', 'objects': ['ontology/object/item_a.md']}
    assert coverage.save(root, {'ITEM-02': mapping})['complete']
    ledger = json.loads((root / coverage.LEDGER).read_text(encoding='utf-8'))
    for entry in ledger['items'].values():
        entry.pop('candidate', None)
    main_write(root, coverage.LEDGER, json.dumps(ledger), 'test: synthetic legacy mapping')
    report = (root / 'research/report.md').read_text(encoding='utf-8').replace('item_b', 'item_c')
    main_write(root, 'research/report.md', report, 'test: synthetic changed candidate')
    original = (root / coverage.LEDGER).read_bytes()
    before = {path.name: path.read_bytes() for path in (root / 'ontology/object').glob('*.md')}
    run = start(client, pid, scope={'until_node': 'core.object'})
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage_recovery'
    draft = changesets.existing_copy(root)
    assert draft is not None
    assert coverage.status(draft)['reason'] == 'mapping_pending'
    evidence = (draft / coverage.LEDGER).read_bytes()
    resumed = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert resumed.status_code == 200, resumed.text
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage_recovery'
    assert AutoEngine.sent == []
    assert (draft / coverage.LEDGER).read_bytes() == evidence
    assert (root / coverage.LEDGER).read_bytes() == original
    assert coverage.save(draft, {'ITEM-02': mapping})['complete']
    resumed = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert resumed.status_code == 200, resumed.text
    wait_state(client, pid, run['run_id'], 'completed')
    assert AutoEngine.sent == []
    assert coverage.status(root)['complete']
    assert {path.name: path.read_bytes() for path in (root / 'ontology/object').glob('*.md')} == before


def test_old_multistep_run_recovers_evidence_before_operations(ab, monkeypatch):
    from tests.test_autobuild_old_runs import _paused_old_run

    client, _manager, pid, root = ab
    _migration_inputs(root)
    run = _paused_old_run(pid, root)
    store.update(pid, run['run_id'], lambda record: record.update(units=record['units'][:1]))

    def script(self, text):
        assert text == '/ontology-extract-operation'
        copy = Path(self.ctx.cwd)
        assert contracts.for_project(copy).load('object_coverage').status(copy)['complete']
        return [result()]

    monkeypatch.setattr(AutoEngine, '_script', script)
    response = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/resume")
    assert response.status_code == 200, response.text
    ended = wait_state(client, pid, run['run_id'], 'completed', 'paused')
    assert ended['state'] == 'completed', ended.get('pause_reason')
    assert AutoEngine.sent == ['/ontology-extract-operation']


@pytest.mark.parametrize('action, expected', [('stop-at-safe-point', 'stopped'), ('convert-to-l2', 'converted')])
def test_source_recovery_pause_keeps_stop_and_convert_behavior(ab, action, expected):
    client, _manager, pid, root = ab
    _migration_inputs(root, missing_material=True)
    original = (root / 'ontology/object/item_a.md').read_bytes()
    run = start(client, pid, scope={'until_node': 'core.operation'})
    paused = wait_state(client, pid, run['run_id'], 'paused')
    assert paused['pause_reason'] == 'object_coverage_recovery'
    response = client.post(f"/api/v1/projects/{pid}/autobuild/runs/{run['run_id']}/{action}")
    assert response.status_code == 200, response.text
    wait_state(client, pid, run['run_id'], expected)
    assert AutoEngine.sent == []
    assert (root / 'ontology/object/item_a.md').read_bytes() == original
