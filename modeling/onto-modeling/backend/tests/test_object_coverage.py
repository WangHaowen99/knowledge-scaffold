"""Synthetic partial-extraction coverage, planning, and pinned-core regressions."""

import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from app import config
from app.services.autobuild import plan, policy
from app.services.flow import conditions, model, state, view
from app.services.packs import builtin, contracts, lockfile
from app.services.session_host import injection
from app.services.workspace import WorkspaceManager, _git
from tests import proc
from tests.test_changesets import obj


@pytest.fixture
def coverage_project(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path / 'data')
    manager = WorkspaceManager(tmp_path / 'data', Path(config.ASSETS_DIR))
    pid = manager.create_project('workspace_demo', owner='operator_a')['id']
    root = manager.project_root(pid)
    (root / 'research/report.md').write_text(
        '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- |\n'
        '| ITEM-01 | item_a | 对象 |\n| ITEM-02 | item_b | 对象 |\n'
        '| ITEM-03 | operation_a | 操作 |\n', encoding='utf-8')
    _accept(root)
    _object(root, 'item_a')
    _commit(root)
    return manager, pid, root, contracts.default().load('object_coverage')


def _accept(root):
    review = contracts.default().load('research_review')
    review.write_review(root, 'passed', review.file_revisions(root, ['research/report.md']), [], [])


def _object(root, name):
    (root / f'ontology/object/{name}.md').write_text(obj(name, '合成对象'), encoding='utf-8')


def _commit(root):
    _git(root, 'add', '-A')
    _git(root, 'commit', '--allow-empty', '-q', '-m', 'test: synthetic coverage')


def _coverage_states(result):
    return {item['item_id']: item['status'] for item in result['items']}


@pytest.mark.parametrize('root_level', [logging.INFO, logging.CRITICAL])
@pytest.mark.parametrize('outcome, expected_code', [('pending', 1), ('complete', 0), ('error', 2)])
def test_cli_json_and_exit_codes_ignore_root_logging(
        coverage_project, monkeypatch, capsys, root_level, outcome, expected_code):
    _manager, _pid, root, coverage = coverage_project
    if outcome == 'complete':
        _object(root, 'item_b')
    action = 'resolve' if outcome == 'error' else 'status'
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, 'argv', ['object_coverage.py', action])
    root_logger = logging.getLogger()
    monkeypatch.setattr(root_logger, 'level', root_level)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter('unexpected root log: %(message)s'))
    monkeypatch.setattr(root_logger, 'handlers', [handler])
    capsys.readouterr()
    try:
        for _ in range(2):
            assert coverage.main() == expected_code
            captured = capsys.readouterr()
            assert captured.err == ''
            assert captured.out.endswith('\n')
            assert len(captured.out.splitlines()) == 1
            payload = json.loads(captured.out)
            assert payload['complete'] is (outcome == 'complete')
            if outcome == 'error':
                assert payload == {'complete': False, 'reason': 'resolve 需要 --item 和 --objects'}
                assert '需要' in captured.out
            else:
                assert payload['pending'] == (1 if outcome == 'pending' else 0)
    finally:
        handler.close()


def pin_research_contract(manager, pid, tmp_path, source=None):
    """Install a distinct synthetic checker, or an explicitly supplied released core."""
    if source is None:
        source = tmp_path / 'contract-source'
        shutil.copytree(contracts._image_scripts().parent, source, ignore=shutil.ignore_patterns('__pycache__'))
        review = source / 'scripts/research_review.py'
        version = contracts.default().load('research_review').CHECKER_VERSION - 1
        text, count = re.subn(r'^CHECKER_VERSION = \d+$', f'CHECKER_VERSION = {version}',
                             review.read_text(encoding='utf-8'), flags=re.MULTILINE)
        assert count == 1
        review.write_text(text, encoding='utf-8')
        staged = tmp_path / 'contract-package'
        builtin.stage(source, staged)
        source = staged
    installed = manager.packs.repository.install(source, origin='test', by='operator_a')
    root = manager.project_root(pid)
    lock = lockfile.read(root)
    lock.upsert(manager.packs.entry_for('core', installed['version'], follow=False))
    lockfile.write(root, lock)
    manager.packs.apply(root)
    _commit(root)
    return contracts.for_project(root)


def assert_project_coverage_contract(manager, pid, root, *, complete):
    """Exercise CLI, project flow, reminders and the runner against the same receipt."""
    from app.services.autobuild import runner as runner_module

    cli = proc.run([sys.executable, str(root / '.claude/scripts/object_coverage.py'), 'status'],
                   cwd=root, text=True, capture_output=True, timeout=30)
    assert cli.returncode == (0 if complete else 1), cli.stderr
    assert json.loads(cli.stdout)['complete'] is complete
    # A legacy module without the assembly-installed guard must also use the project's checker.
    legacy = ModuleType('synthetic_legacy_coverage')
    exec('def evaluate(flow, root): return {"object": True}\n'
         'def node_hits(flow, root, probes=None): return {"core.object": True}\n'
         'def progress(flow, root, probes=None): return {"hits": node_hits(flow, root, probes)}\n'
         'def legacy_stage(flow, root, probes=None): return "objects" if probes["object"] else "research"\n',
         legacy.__dict__)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner_module, '_ws', lambda: manager)
        actual = {
            'runtime_pending': runner_module._object_coverage_pending(pid, mainline=True),
            'hint_pending': bool(injection.object_coverage_hint(root)),
            'flow_complete': model.progress(root)['hits']['core.object'],
            'legacy_complete': conditions.with_kernel_probes(legacy, root).node_hits({}, root)['core.object'],
        }
    assert actual == {'runtime_pending': not complete, 'hint_pending': not complete,
                      'flow_complete': complete, 'legacy_complete': complete}


def test_pinned_research_receipt_agrees_across_cli_flow_hints_and_runner(coverage_project, tmp_path):
    manager, pid, root, _coverage = coverage_project
    library = pin_research_contract(manager, pid, tmp_path)
    review = library.load('research_review')
    review.write_review(root, 'passed', review.file_revisions(root, ['research/report.md']), [], [])
    assert contracts.default().load('research_review').review_status(root)['reason'] == 'checker_upgraded'
    coverage = library.load('object_coverage')
    assert not coverage.save(root)['complete']
    assert_project_coverage_contract(manager, pid, root, complete=False)
    _object(root, 'item_b')
    assert coverage.save(root)['complete']
    assert_project_coverage_contract(manager, pid, root, complete=True)
    # Pinning a checker does not exempt changed sources from revalidation.
    report = root / 'research/report.md'
    report.write_text(report.read_text(encoding='utf-8') + '\n合成来源已更新\n', encoding='utf-8')
    assert_project_coverage_contract(manager, pid, root, complete=False)


@pytest.mark.parametrize('complete', [False, True])
@pytest.mark.parametrize('pinned', [False, True])
def test_minimal_core_without_coverage_module_keeps_runtime_checks_usable(tmp_path, monkeypatch, complete, pinned):
    from tests.pack_helpers import make_assets

    monkeypatch.setattr(config, 'DATA_DIR', tmp_path / 'data')
    assets = make_assets(tmp_path)
    scripts = assets / 'workspace-toolkit/scripts'
    if pinned:
        original = (contracts._image_scripts() / 'research_review.py').read_text(encoding='utf-8')
        version = contracts.default().load('research_review').CHECKER_VERSION - 1
        text = re.sub(r'^CHECKER_VERSION = \d+$', f'CHECKER_VERSION = {version}', original, flags=re.MULTILINE)
        (scripts / 'research_review.py').write_text(text, encoding='utf-8')
    assert not (scripts / 'object_coverage.py').exists()
    assert not (scripts / 'flow_state.py').exists()
    manager = WorkspaceManager(tmp_path / 'data', assets)
    pid = manager.create_project('minimal_core', owner='operator_a')['id']
    root = manager.project_root(pid)
    library = contracts.for_project(root)
    coverage = library.load('object_coverage')
    review = library.load('research_review')
    assert coverage.research_review is review
    assert library.load('flow_state').research_review is review
    assert manager.packs.assembler.verify((root / '.claude').resolve()) == []
    if pinned:
        installed_review = root / '.claude/scripts/research_review.py'
        assert installed_review.read_bytes() == (scripts / 'research_review.py').read_bytes()
    (root / 'research/report.md').write_text(
        '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- |\n'
        '| ITEM-01 | item_a | 对象 |\n| ITEM-02 | item_b | 对象 |\n', encoding='utf-8')
    review.write_review(root, 'passed', review.file_revisions(root, ['research/report.md']), [], [])
    if pinned:
        assert contracts.default().load('research_review').review_status(root)['reason'] == 'checker_upgraded'
    _object(root, 'item_a')
    if complete:
        _object(root, 'item_b')
    _commit(root)
    assert_project_coverage_contract(manager, pid, root, complete=complete)


@pytest.mark.parametrize('name', ['object_coverage', 'research_review'])
def test_invalid_coverage_contract_does_not_fall_back_to_image(coverage_project, monkeypatch, name):
    from app.services.autobuild import runner as runner_module

    manager, pid, root, _coverage = coverage_project
    target = root / f'.claude/scripts/{name}.py'
    target.write_text(target.read_text(encoding='utf-8') + '\n# Synthetic checksum mismatch.\n', encoding='utf-8')
    monkeypatch.setattr(contracts, '_LIBRARIES', {})
    monkeypatch.setattr(runner_module, '_ws', lambda: manager)
    with pytest.raises(ImportError, match='与装配清单不一致'):
        model.load_for(root)
    with pytest.raises(ImportError, match='与装配清单不一致'):
        injection.object_coverage_hint(root)
    with pytest.raises(ImportError, match='与装配清单不一致'):
        runner_module._object_coverage_pending(pid, mainline=True)


def test_partial_extraction_agrees_across_progress_planning_cli_and_hints(coverage_project):
    _manager, _pid, root, coverage = coverage_project
    result = coverage.status(root)
    assert result['applicable'] and not result['complete']
    assert _coverage_states(result) == {'ITEM-01': 'resolved', 'ITEM-02': 'pending'}
    flow = model.load_for(root)
    probes = model.flow_state(root).evaluate(flow, root)
    assert probes['object']  # Existing-file semantics remain available to other checks.
    hits = model.flow_state(root).node_hits(flow, root, probes)
    assert not hits['core.object']
    assert state.compute(root, flow, hits, persist=False)['core.object']['state'] == 'ready'
    assert not model.progress(root)['hits']['core.object']
    units, rows = plan.lay_out(root, flow, policy.defaults())
    assert units[0]['id'] == 'core.object'
    assert next(row for row in rows if row['id'] == 'core.object')['included']
    assert 'ITEM-02' in injection.object_coverage_hint(root)
    built = view.build(root)
    assert next(node for node in built['nodes'] if node['id'] == 'core.object')['state'] == 'ready'
    result = proc.run([sys.executable, str(root / '.claude/scripts/state_helper.py'), 'suggest'],
                      cwd=root, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert '提取对象' in result.stdout
    assert not (root / coverage.LEDGER).exists()  # Reading or previewing never mutates content.


def test_complete_mapping_retains_progress_after_ordinary_attribute_edits(coverage_project):
    _manager, _pid, root, coverage = coverage_project
    coverage.save(root)
    _object(root, 'item_b')
    result = coverage.save(root)
    assert result['complete']
    _commit(root)
    flow = model.load_for(root)
    hits = model.flow_state(root).node_hits(flow, root)
    state.compute(root, flow, hits)
    path = root / 'ontology/object/item_a.md'
    path.write_text(path.read_text(encoding='utf-8').replace('合成对象', '更新后的合成描述'), encoding='utf-8')
    _commit(root)
    assert coverage.status(root)['complete']
    assert plan.node_states(root, flow)['core.object'] == 'confirmed'
    units, _rows = plan.lay_out(root, flow, policy.defaults())
    assert 'core.object' not in [unit['id'] for unit in units]


def test_existing_downstream_outputs_do_not_demote_pending_candidates_to_backfill(coverage_project):
    _manager, _pid, root, _coverage = coverage_project
    (root / 'reports/check-rule.md').write_text('- [x] 合成规则检查通过\n', encoding='utf-8')
    (root / 'ontology/operation/operation_a.md').write_text('# 合成操作\n', encoding='utf-8')
    _commit(root)
    built = view.build(root)
    node = next(item for item in built['nodes'] if item['id'] == 'core.object')
    assert not node['flags']['backfill']
    assert node['counts_in_progress']
    assert built['suggestions']['primary']['action']['command'] == '/ontology-extract-object'


def test_empty_object_file_does_not_resolve_a_candidate(coverage_project):
    _manager, _pid, root, coverage = coverage_project
    (root / 'ontology/object/item_b.md').write_text('# 占位\n', encoding='utf-8')
    assert _coverage_states(coverage.status(root))['ITEM-02'] == 'pending'
    with pytest.raises(ValueError, match='属性定义'):
        coverage.save(root, {'ITEM-02': {'status': 'resolved', 'objects': ['ontology/object/item_b.md']}})


def test_mapping_and_ledger_symlinks_are_rejected(coverage_project, tmp_path):
    _manager, _pid, root, coverage = coverage_project
    external = tmp_path / 'external.md'
    external.write_text(obj('item_b', '合成对象'), encoding='utf-8')
    (root / 'ontology/object/item_b.md').symlink_to(external)
    assert coverage.status(root)['reason'] == 'invalid_coverage'
    with pytest.raises(ValueError, match='符号链接'):
        coverage.save(root)
    (root / 'ontology/object/item_b.md').unlink()
    (root / coverage.LEDGER).symlink_to(external)
    assert coverage.status(root)['reason'] == 'invalid_coverage'
    with pytest.raises(ValueError, match='符号链接'):
        coverage.save(root)
    assert external.read_text(encoding='utf-8') == obj('item_b', '合成对象')


def test_source_pending_cannot_be_overridden_by_a_mapping(coverage_project):
    _manager, _pid, root, coverage = coverage_project
    review = contracts.default().load('research_review')
    (root / review.REVIEW_FILE).unlink()
    assert not coverage.status(root)['complete']
    with pytest.raises(ValueError, match='资料分析尚未通过'):
        coverage.save(root, {'ITEM-02': {'status': 'resolved', 'objects': ['ontology/object/item_a.md']}})


def test_coverage_command_paginates_and_bounds_long_fields(coverage_project):
    _manager, _pid, _root, coverage = coverage_project
    item = {'item_id': 'x' * 500, 'name': 'y' * 1000, 'status': 'pending', 'sources': ['z' * 1000] * 20}
    result = {'applicable': True, 'complete': False, 'items': [item] * 101}
    page = coverage.summary(result)
    assert page['total'] == 101 and page['pending'] == 101
    assert len(page['items']) == 50 and page['next_offset'] == 50
    assert len(json.dumps(page)) < 220_000
    assert len(coverage.summary(result, 100)['items']) == 1
    assert coverage.summary(result, 100)['next_offset'] is None


def test_multiple_candidates_can_map_to_one_existing_object(coverage_project):
    _manager, _pid, root, coverage = coverage_project
    result = coverage.save(root, {'ITEM-02': {'status': 'resolved', 'objects': ['ontology/object/item_a.md']}})
    assert result['complete']
    assert _coverage_states(result) == {'ITEM-01': 'resolved', 'ITEM-02': 'resolved'}


@pytest.mark.parametrize('change', ['delete', 'rename', 'research'])
def test_coverage_invalidates_on_removed_mapping_or_changed_source(coverage_project, change):
    _manager, _pid, root, coverage = coverage_project
    _object(root, 'item_b')
    assert coverage.save(root)['complete']
    if change == 'delete':
        (root / 'ontology/object/item_b.md').unlink()
    elif change == 'rename':
        (root / 'ontology/object/item_b.md').rename(root / 'ontology/object/item_c.md')
    else:
        report = root / 'research/report.md'
        report.write_text(report.read_text(encoding='utf-8') + '\n合成资料补充。\n', encoding='utf-8')
        assert not coverage.status(root)['complete']
        _accept(root)
    assert not coverage.status(root)['complete']
    if change == 'research':
        assert coverage.status(root)['reason'] == 'source_changed'
        assert coverage.save(root)['complete']
    else:
        assert _coverage_states(coverage.status(root))['ITEM-02'] == 'pending'


def _decision(root, *, by='user', exclude=True):
    module = contracts.default().load('blueprint')
    doc = module.full()
    doc['questions'] = [{'id': 'q1', 'title': '是否纳入建模范围', 'target': {'kind': 'item', 'name': 'item_b'},
                         'category': '范围',
                         'options': [{'id': 'a', 'label': '不纳入本项目' if exclude else '留待后续'}],
                         'answer': {'by': by, 'option_id': 'a', 'at': 'synthetic'}}]
    module.save(root, doc)


def test_only_explicit_user_scope_decision_can_exclude_candidate(coverage_project):
    _manager, _pid, root, coverage = coverage_project
    _decision(root)
    entry = coverage.exclusion_entry(root, 'q1', '合成用户决定')
    assert coverage.save(root, {'ITEM-02': entry})['complete']
    contracts.default().load('decisions').mark_applied(root, ['q1'])
    assert coverage.status(root)['complete']
    _decision(root, by='auto')
    assert not coverage.status(root)['complete']
    with pytest.raises(ValueError, match='用户确认'):
        coverage.save(root, {'ITEM-02': coverage.exclusion_entry(root, 'q1', '自动决定不能缩小范围')})
    _decision(root, exclude=False)
    with pytest.raises(ValueError, match='用户确认'):
        coverage.save(root, {'ITEM-02': coverage.exclusion_entry(root, 'q1', '只是本轮延期')})


@pytest.mark.parametrize('invalid', ['{bad', '{"format":"future","items":{}}'])
def test_bad_ledger_does_not_pass_or_get_silently_overwritten(coverage_project, invalid):
    _manager, _pid, root, coverage = coverage_project
    (root / coverage.LEDGER).write_text(invalid, encoding='utf-8')
    assert coverage.status(root)['reason'] == 'invalid_coverage'
    with pytest.raises(ValueError):
        coverage.save(root)
    assert (root / coverage.LEDGER).read_text(encoding='utf-8') == invalid


@pytest.mark.parametrize('target', ['../outside.md', 'ontology/object/../../outside.md',
                                    'ontology/object/index.md', '/tmp/object.md'])
def test_mapping_cannot_escape_object_documents(coverage_project, target):
    _manager, _pid, root, coverage = coverage_project
    with pytest.raises(ValueError):
        coverage.save(root, {'ITEM-02': {'status': 'resolved', 'objects': [target]}})
    assert not (root / coverage.LEDGER).exists()


def test_ordinary_and_schema_projects_keep_their_existing_flow(coverage_project):
    manager, pid, root, coverage = coverage_project
    manager._update_meta(pid, schema_mode='schema')
    assert coverage.status(root) == {'applicable': False, 'complete': True, 'reason': 'schema_mode', 'items': []}
    manager._update_meta(pid, schema_mode='free')
    (root / 'research/report.md').unlink()
    assert not coverage.status(root)['applicable']
    flow = model.load_for(root)
    assert model.flow_state(root).node_hits(flow, root)['core.object']


@pytest.mark.parametrize('had_ledger', [False, True])
@pytest.mark.parametrize('has_object', [False, True])
def test_sync_without_candidates_uses_current_objects_not_ledger_history(coverage_project, had_ledger, has_object):
    _manager, _pid, root, coverage = coverage_project
    if had_ledger:
        coverage.save(root)
    (root / 'research/report.md').write_text(
        '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- |\n'
        '| ITEM-01 | operation_a | 操作 |\n', encoding='utf-8')
    _accept(root)
    if not has_object:
        (root / 'ontology/object/item_a.md').unlink()
    assert coverage.status(root) == {
        'applicable': False, 'complete': has_object, 'reason': 'no_candidates', 'items': []}
    result = coverage.save(root)
    assert result == {'applicable': False, 'complete': has_object, 'reason': 'no_candidates', 'items': []}
    assert (root / coverage.LEDGER).exists() == had_ledger
    if had_ledger:
        assert json.loads((root / coverage.LEDGER).read_text(encoding='utf-8'))['items'] == {}
    assert model.flow_state(root).node_hits(model.load_for(root), root)['core.object'] == has_object


def test_legacy_flow_module_cannot_skip_pending_objects(coverage_project):
    _manager, _pid, root, _coverage = coverage_project
    # A pinned legacy module whose completion test only sees an object file.
    legacy = ModuleType('synthetic_legacy_flow')
    exec('def evaluate(flow, root): return {"object": True}\n'
         'def node_hits(flow, root, probes=None): return {"core.object": True}\n'
         'def progress(flow, root, probes=None): return {"hits": node_hits(flow, root, probes)}\n'
         'def legacy_stage(flow, root, probes=None): return "objects" if probes["object"] else "research"\n',
         legacy.__dict__)
    wrapped = conditions.with_kernel_probes(legacy, root)
    assert not wrapped.node_hits({}, root)['core.object']
    assert not wrapped.progress({}, root)['hits']['core.object']
    assert wrapped.legacy_stage({}, root) == 'research'


def test_assembler_installs_guard_into_pinned_core_cli(coverage_project, tmp_path):
    from app.services.packs.assembler import _install_coverage

    _manager, _pid, root, _coverage = coverage_project
    scripts = tmp_path / 'legacy/scripts'
    scripts.mkdir(parents=True)
    source = contracts._image_scripts()
    legacy = (source / 'flow_state.py').read_text(encoding='utf-8').replace(
        'import object_coverage  # noqa: E402 - install after function definitions\n'
        'object_coverage.install_flow_checks(globals())\n', '')
    (scripts / 'flow_state.py').write_text(legacy, encoding='utf-8')
    # Standalone old modules resolve siblings from their pinned directory.
    for path in source.glob('*.py'):
        if path.name not in ('flow_state.py', 'object_coverage.py'):
            shutil.copyfile(path, scripts / path.name)
    _install_coverage(scripts.parent, {'scripts/flow_state.py': 'core'})
    check = proc.run([sys.executable, '-c',
                      'import flow_state; from pathlib import Path; '
                      'flow={"nodes":[{"id":"core.object","done":["object"]}],'
                      '"probes":{"object":{"files":["ontology/object"],"glob":"*.md"}}}; '
                      'print(flow_state.node_hits(flow,Path.cwd())["core.object"])'],
                     cwd=root, env={**os.environ, 'PYTHONPATH': str(scripts)},
                     text=True, capture_output=True, timeout=30)
    assert check.returncode == 0, check.stderr
    assert check.stdout.strip() == 'False'
    (scripts.parent / 'flow.yaml').write_text(json.dumps({
        'nodes': [{'id': 'core.object', 'done': ['object']}],
        'probes': {'object': {'files': ['ontology/object'], 'glob': '*.md'}},
    }), encoding='utf-8')
    standalone = proc.run([sys.executable, str(scripts / 'flow_state.py'), str(root)],
                          cwd=root, text=True, capture_output=True, timeout=30)
    assert standalone.returncode == 0, standalone.stderr
    assert not json.loads(standalone.stdout)['nodes']['core.object']


def test_ledger_reverts_with_the_object_round(coverage_project):
    from app.kernel.changesets import service, store
    from app.kernel.writepath import ChangeTx, Origin

    manager, pid, root, coverage = coverage_project
    coverage.save(root)
    _commit(root)
    before = (root / coverage.LEDGER).read_bytes()
    with ChangeTx(manager, pid, Origin('agent', 'operator_a')) as tx:
        tx.write('ontology/object/item_b.md', obj('item_b', '合成对象'))
        # Register before the CLI-style update so the transaction also has its before-image.
        tx.write(coverage.LEDGER, before)
        assert coverage.save(root)['complete']
        commit = tx.commit('test: synthetic completed extraction').commit
    record = store.record_closed(root, state='merged', merged={'commit': commit}, purpose='synthetic extraction')
    service.revert_merged(manager, pid, record['id'], actor='operator_a')
    assert not (root / 'ontology/object/item_b.md').exists()
    assert (root / coverage.LEDGER).read_bytes() == before
    assert not coverage.status(root)['complete']


@pytest.mark.parametrize('existing_ledger', [False, True])
def test_assistant_cli_ledger_survives_commit_merge_and_revert(coverage_project, existing_ledger, monkeypatch):
    from app.kernel.changesets import service, worktree
    from tests.test_guard_bypass import bash, denied, run_guard, write

    manager, pid, root, coverage = coverage_project
    monkeypatch.setattr(service, '_activity_provider', None)
    if existing_ledger:
        coverage.save(root)
        _commit(root)
    before = (root / coverage.LEDGER).read_bytes() if existing_ledger else None
    lock = (root / '.onto/packs.lock').read_bytes()
    copy = service.copy_for_turn(manager, pid, root)
    _object(copy, 'item_c')  # A renamed candidate must retain its explicit mapping.
    args = ['.claude/scripts/object_coverage.py', 'resolve', '--item', 'ITEM-02',
            '--objects', 'ontology/object/item_c.md']
    for guard in ('toolset', 'resource', 'lock', 'scope'):
        assert not denied(run_guard(copy, guard, bash('python3 ' + ' '.join(args))))
    assert denied(run_guard(copy, 'toolset', write(coverage.LEDGER)))
    assert denied(run_guard(copy, 'toolset', write('.onto/packs.lock')))
    result = proc.run([sys.executable, *args], cwd=copy, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    expected = (copy / coverage.LEDGER).read_bytes()

    snapshot = worktree.snapshot(copy)
    assert worktree.read_blob(copy, snapshot, coverage.LEDGER) == expected
    assert not denied(run_guard(copy, 'toolset', bash('git add .onto/object-coverage.json ontology/object/')))
    _git(copy, 'add', '--', coverage.LEDGER, 'ontology/object/')
    hook = proc.run(['bash', str(copy / '.claude/scripts/pre_commit_check.sh')], cwd=copy,
                    env={**os.environ, 'ONTO_COMMIT_HOOK': '1'}, text=True, capture_output=True, timeout=30)
    assert hook.returncode == 0, hook.stderr
    assert '"block"' not in hook.stdout, hook.stdout
    # Backend collection must keep this ledger but continue to strip package lock edits.
    (copy / '.onto/packs.lock').write_text('{}\n', encoding='utf-8')
    worktree.commit_pending(copy, 'test: synthetic mapped extraction')
    assert worktree.read_blob(copy, 'HEAD', coverage.LEDGER) == expected
    assert worktree.read_blob(copy, 'HEAD', '.onto/packs.lock') == lock
    record = service.observe(manager, pid, running=False, conversation_id='default',
                             exec_record={'id': 'ex-synthetic', 'command_label': '提取对象',
                                          'node': {'id': 'core.object', 'version': 'core@0.7.2'}})
    assert record is not None
    service.merge(manager, pid, record['id'], actor='operator_a')
    assert (root / coverage.LEDGER).read_bytes() == expected
    assert (root / '.onto/packs.lock').read_bytes() == lock
    assert coverage.status(root)['complete']
    service.revert_merged(manager, pid, record['id'], actor='operator_a')
    assert worktree.read_blob(root, 'HEAD', coverage.LEDGER) == before
    assert not (root / 'ontology/object/item_c.md').exists()
    assert not coverage.status(root)['complete']
