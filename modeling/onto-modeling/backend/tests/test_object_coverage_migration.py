"""Synthetic project transfers must recover evidence, not regenerate existing objects."""

import json
from pathlib import Path
import shutil
import sys
import zipfile

import pytest

from app import config
from app.services.flow import model, view
from app.services.packs import builtin, contracts
from app.services.session_host import injection
from app.services.workspace import WorkspaceManager, _git
from tests import proc
from tests.test_changesets import obj
from tests.test_object_coverage import _decision, pin_research_contract
from tests.test_research_review import make_report, row


@pytest.fixture
def migration_project(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path / 'data')
    manager = WorkspaceManager(tmp_path / 'data', Path(config.ASSETS_DIR))
    pid = manager.create_project('project_alpha', owner='operator_a')['id']
    root = manager.project_root(pid)
    (root / 'resource/others').mkdir(parents=True, exist_ok=True)
    (root / 'resource/others/订单表.csv').write_text('ORDER_ID,AMOUNT\n1,2\n', encoding='utf-8')
    (root / 'resource/others/说明.md').write_text(
        '合成来源\n\n| 业务项 | 规则 |\n| --- | --- |\n'
        '| ITEM-01 | RULE-01 |\n| ITEM-02 | RULE-02 |\n', encoding='utf-8')
    (root / 'resource/materials.json').write_text(json.dumps({
        'resource/others/订单表.csv': {'purpose': 'schema', 'reading_mode': 'full'},
    }, ensure_ascii=False), encoding='utf-8')
    (root / 'research/report.md').write_text(make_report([
        row('ITEM-01', 'RULE-01', name='item_a'),
        row('ITEM-02', 'RULE-02', '订单表.AMOUNT', name='item_b'),
    ]), encoding='utf-8')
    for name in ('item_a', 'item_b'):
        (root / f'ontology/object/{name}.md').write_text(obj(name, '保留的合成对象'), encoding='utf-8')
    library = contracts.for_project(root)
    checked = library.load('research_checker').run_check(root)
    assert checked['status'] == 'passed', checked
    assert library.load('research_review').accepted(root)
    _git(root, 'add', '-A')
    _git(root, 'commit', '-m', 'test: synthetic migration inputs')
    return manager, pid, root, library.load('object_coverage')


def _transfer(project, tmp_path):
    manager, pid, root, _coverage = project
    before = _git(root, 'rev-parse', 'HEAD').strip()
    archive = manager.export_zip(pid, 'workspace', tmp_path / 'transfer.zip')
    with zipfile.ZipFile(archive) as package:
        assert '.ontology-state/research-review.json' not in package.namelist()
    imported = manager.import_transfer_zip(archive, owner='operator_b', name='project_beta')
    restored = manager.project_root(imported['id'])
    assert _git(restored, 'show', f'{before}:ontology/object/item_a.md')
    assert not (restored / '.ontology-state/research-review.json').exists()
    return restored, contracts.for_project(restored).load('object_coverage')


def _objects(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in (root / 'ontology/object').rglob('*.md')}


def test_legacy_transfer_recovers_complete_objects_without_regeneration(migration_project, tmp_path):
    restored, coverage = _transfer(migration_project, tmp_path)
    original = _objects(restored)
    before = _git(restored, 'rev-parse', 'HEAD')
    status = coverage.summary(coverage.status(restored))
    assert status['reason'] == 'source_pending'
    assert status['missing'] == 0 and status['unverified'] == 2
    assert status['next_action'] == 'recover'
    result = coverage.recover(restored)
    assert result['complete']
    assert _objects(restored) == original
    assert _git(restored, 'rev-parse', 'HEAD') == before
    ledger = restored / coverage.LEDGER
    receipt = restored / '.ontology-state/research-review.json'
    evidence = ledger.read_bytes(), receipt.read_bytes(), ledger.stat().st_mtime_ns
    assert coverage.recover(restored)['complete']
    assert (ledger.read_bytes(), receipt.read_bytes(), ledger.stat().st_mtime_ns) == evidence


def test_real_partial_transfer_stays_blocked_and_only_identifies_missing_candidate(migration_project, tmp_path):
    _manager, _pid, root, _coverage = migration_project
    (root / 'ontology/object/item_b.md').unlink()
    restored, coverage = _transfer(migration_project, tmp_path)
    original = _objects(restored)
    result = coverage.summary(coverage.recover(restored))
    assert not result['complete']
    assert result['missing'] == 1 and result['unverified'] == 0
    assert result['next_action'] == 'extract_missing'
    assert {i['item_id']: i['status'] for i in result['items']} == {
        'ITEM-01': 'resolved', 'ITEM-02': 'pending'}
    assert _objects(restored) == original


@pytest.mark.parametrize('relationship', ['merged_alias', 'excluded'])
@pytest.mark.parametrize('legacy', [False, True])
def test_transfer_keeps_and_revalidates_business_mapping_only(migration_project, tmp_path, relationship, legacy):
    _manager, _pid, root, coverage = migration_project
    if relationship == 'merged_alias':
        (root / 'ontology/object/shared.md').write_text(obj('shared', '合成合并对象'), encoding='utf-8')
        updates = {key: {'status': 'resolved', 'objects': ['ontology/object/shared.md']}
                   for key in ('ITEM-01', 'ITEM-02')}
    else:
        _decision(root)
        updates = {'ITEM-02': coverage.exclusion_entry(root, 'q1', '合成用户排除决定')}
    assert coverage.save(root, updates)['complete']
    if legacy:
        path = root / coverage.LEDGER
        ledger = json.loads(path.read_text(encoding='utf-8'))
        for entry in ledger['items'].values():
            entry.pop('candidate', None)
        path.write_text(json.dumps(ledger), encoding='utf-8')
    restored, imported_coverage = _transfer(migration_project, tmp_path)
    assert (restored / coverage.LEDGER).is_file()
    assert not imported_coverage.status(restored)['complete']
    result = imported_coverage.recover(restored)
    assert result['complete']
    items = {item['item_id']: item for item in result['items']}
    for key, entry in updates.items():
        assert items[key]['status'] == entry['status']
        if entry['status'] == 'resolved':
            assert items[key]['objects'] == entry['objects']
        else:
            assert items[key]['decision_revision'] == entry['decision_revision']


@pytest.mark.parametrize('changed', ['receipt_missing', 'checker_upgraded', 'source_changed'])
def test_recovery_revalidates_alias_mapping_in_existing_project(migration_project, monkeypatch, changed):
    _manager, _pid, root, coverage = migration_project
    assert coverage.save(root, {
        'ITEM-02': {'status': 'resolved', 'objects': ['ontology/object/item_a.md']},
    })['complete']
    review = coverage.research_review
    if changed == 'receipt_missing':
        (root / review.REVIEW_FILE).unlink()
    elif changed == 'checker_upgraded':
        monkeypatch.setattr(review, 'CHECKER_VERSION', review.CHECKER_VERSION + 1)
    else:
        with (root / 'research/report.md').open('a', encoding='utf-8') as output:
            output.write('\n合成补充说明。\n')
    assert not coverage.status(root)['complete']
    assert coverage.recover(root)['complete']
    saved = json.loads((root / coverage.LEDGER).read_text(encoding='utf-8'))
    assert saved['items']['ITEM-02']['objects'] == ['ontology/object/item_a.md']


def test_corrupt_ledger_never_gets_silently_reset(migration_project):
    _manager, _pid, root, coverage = migration_project
    path = root / coverage.LEDGER
    path.write_text('{synthetic-invalid', encoding='utf-8')
    assert coverage.status(root)['reason'] == 'invalid_coverage'
    with pytest.raises(ValueError):
        coverage.recover(root)
    assert path.read_text(encoding='utf-8') == '{synthetic-invalid'


@pytest.mark.parametrize('invalid', ['old_candidate_columns', 'missing_material'])
def test_unverifiable_sources_are_not_treated_as_no_candidates(migration_project, invalid):
    _manager, _pid, root, coverage = migration_project
    if invalid == 'old_candidate_columns':
        report = make_report([row('ITEM-01', 'RULE-01', name='item_a')], category_column=False)
        (root / 'research/report.md').write_text(report, encoding='utf-8')
        assert coverage.status(root)['reason'] == 'invalid_coverage'
        with pytest.raises(ValueError):
            coverage.recover(root)
    else:
        (root / 'resource/others/说明.md').unlink()
        result = coverage.recover(root)
        assert not result['complete']
        assert result['reason'] == 'source_pending'
        assert result['next_action'] == 'recover'
        assert result['source_status'] in ('failed', 'unverifiable')
    assert not (root / coverage.LEDGER).exists()


def test_pending_source_exposes_recovery_action_in_ui_cli_and_session(migration_project, tmp_path):
    restored, coverage = _transfer(migration_project, tmp_path)
    built = view.build(restored)
    assert not model.progress(restored)['hits']['core.object']
    assert '恢复覆盖' in built['suggestions']['primary']['action']['text']
    notice = next(notice for notice in built['notices'] if notice['kind'] == 'object_coverage_recovery')
    assert notice['actions'] == [{'label': '核对资料', 'type': 'navigate', 'page': 'resources'}]
    assert '待核验' in injection.object_coverage_hint(restored)
    cli = proc.run([sys.executable, str(restored / '.claude/scripts/state_helper.py'), 'suggest'],
                   cwd=restored, text=True, capture_output=True, timeout=30)
    assert cli.returncode == 0, cli.stderr
    assert '恢复覆盖' in json.loads(cli.stdout)['primary']['action']['text']
    recovered = proc.run([sys.executable, str(restored / '.claude/scripts/object_coverage.py'), 'recover'],
                         cwd=restored, text=True, capture_output=True, timeout=30)
    assert recovered.returncode == 0, recovered.stderr
    assert json.loads(recovered.stdout)['complete']
    assert coverage.status(restored)['complete']
    assert all(notice['kind'] != 'object_coverage_recovery' for notice in view.build(restored)['notices'])


def test_renamed_candidate_requires_explicit_mapping_even_after_repeated_recovery(migration_project):
    _manager, _pid, root, coverage = migration_project
    assert coverage.save(root, {'ITEM-02': {
        'status': 'resolved', 'objects': ['ontology/object/item_a.md'],
    }})['complete']
    report = root / 'research/report.md'
    report.write_text(report.read_text(encoding='utf-8').replace('item_b', 'item_c'), encoding='utf-8')
    for _attempt in range(2):
        result = coverage.recover(root)
        assert not result['complete']
        pending = next(item for item in result['items'] if item['item_id'] == 'ITEM-02')
        assert '身份已变化' in pending['reason']
    assert coverage.save(root, {'ITEM-02': {
        'status': 'resolved', 'objects': ['ontology/object/item_a.md'],
    }})['complete']


@pytest.mark.parametrize('changed', ['name', 'report_path', 'report_note'])
@pytest.mark.parametrize('entry_point', ['transfer', 'recover', 'sync'])
def test_legacy_mapping_without_identity_requires_confirmation_after_source_change(
        migration_project, tmp_path, entry_point, changed):
    _manager, _pid, root, coverage = migration_project
    mapping = {'status': 'resolved', 'objects': ['ontology/object/item_a.md']}
    assert coverage.save(root, {'ITEM-02': mapping})['complete']
    ledger_path = root / coverage.LEDGER
    ledger = json.loads(ledger_path.read_text(encoding='utf-8'))
    for entry in ledger['items'].values():
        entry.pop('candidate', None)
    ledger_path.write_text(json.dumps(ledger), encoding='utf-8')
    report = root / 'research/report.md'
    if changed == 'report_path':
        report.rename(root / 'research/renamed.md')
    else:
        text = report.read_text(encoding='utf-8')
        text = text.replace('item_b', 'item_c') if changed == 'name' else text + '\n合成补充说明。\n'
        report.write_text(text, encoding='utf-8')
    if entry_point == 'transfer':
        root, coverage = _transfer(migration_project, tmp_path)
    elif entry_point == 'sync':
        assert contracts.for_project(root).load('research_checker').run_check(root)['status'] == 'passed'
    before, head = _objects(root), _git(root, 'rev-parse', 'HEAD')
    action = coverage.save if entry_point == 'sync' else coverage.recover
    result = coverage.summary(action(root))
    assert not result['complete']
    assert result['reason'] == 'mapping_pending'
    assert result['next_action'] == 'repair_coverage'
    assert result['unverified'] == 1 and result['missing'] == 0
    assert not model.progress(root)['hits']['core.object']
    assert '待确认' in injection.object_coverage_hint(root)
    assert '恢复覆盖' in view.build(root)['suggestions']['primary']['action']['text']
    saved = root / coverage.LEDGER
    pending = json.loads(saved.read_text(encoding='utf-8'))['items']['ITEM-02']
    assert pending['status'] == 'pending'
    assert pending['previous_mapping'] == mapping
    evidence = saved.read_bytes(), saved.stat().st_mtime_ns
    for _attempt in range(2):
        assert not action(root)['complete']
        assert not coverage.status(root)['complete']
        assert (saved.read_bytes(), saved.stat().st_mtime_ns) == evidence
    assert coverage.save(root, {'ITEM-02': mapping})['complete']
    assert 'previous_mapping' not in json.loads(saved.read_text(encoding='utf-8'))['items']['ITEM-02']
    assert _objects(root) == before
    assert _git(root, 'rev-parse', 'HEAD') == head


@pytest.mark.parametrize('changed', ['receipt_missing', 'checker_upgraded'])
def test_legacy_alias_identity_can_be_verified_against_unchanged_sources(migration_project, monkeypatch, changed):
    _manager, _pid, root, coverage = migration_project
    mapping = {'status': 'resolved', 'objects': ['ontology/object/item_a.md']}
    assert coverage.save(root, {'ITEM-02': mapping})['complete']
    path = root / coverage.LEDGER
    ledger = json.loads(path.read_text(encoding='utf-8'))
    for entry in ledger['items'].values():
        entry.pop('candidate', None)
    path.write_text(json.dumps(ledger), encoding='utf-8')
    if changed == 'receipt_missing':
        (root / coverage.research_review.REVIEW_FILE).unlink()
    else:
        review = coverage.research_review
        monkeypatch.setattr(review, 'CHECKER_VERSION', review.CHECKER_VERSION + 1)
    before = _objects(root)
    assert coverage.recover(root)['complete']
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert saved['source_revision'] == ledger['source_revision']
    assert saved['items']['ITEM-02']['objects'] == mapping['objects']
    assert saved['items']['ITEM-02']['candidate']['name'] == 'item_b'
    assert _objects(root) == before


def test_unverifiable_legacy_exclusion_keeps_audit_until_explicit_confirmation(migration_project):
    _manager, _pid, root, coverage = migration_project
    _decision(root)
    exclusion = coverage.exclusion_entry(root, 'q1', '合成范围决定')
    assert coverage.save(root, {'ITEM-02': exclusion})['complete']
    path = root / coverage.LEDGER
    ledger = json.loads(path.read_text(encoding='utf-8'))
    ledger['items']['ITEM-02'].pop('candidate')
    path.write_text(json.dumps(ledger), encoding='utf-8')
    report = root / 'research/report.md'
    report.write_text(report.read_text(encoding='utf-8') + '\n合成补充说明。\n', encoding='utf-8')
    before = _objects(root)
    for _attempt in range(2):
        result = coverage.recover(root)
        assert not result['complete']
        assert result['reason'] == 'mapping_pending'
        saved = json.loads(path.read_text(encoding='utf-8'))['items']['ITEM-02']
        assert saved['previous_mapping'] == exclusion
    assert coverage.save(root, {'ITEM-02': coverage.exclusion_entry(root, 'q1', '合成重新确认')})['complete']
    assert _objects(root) == before


@pytest.mark.parametrize('change', ['automatic_answer', 'decision_revision'])
def test_recovery_does_not_preserve_invalid_exclusion(migration_project, change):
    _manager, _pid, root, coverage = migration_project
    (root / 'ontology/object/item_b.md').unlink()
    _decision(root)
    assert coverage.save(root, {'ITEM-02': coverage.exclusion_entry(root, 'q1', '合成范围决定')})['complete']
    module = coverage.blueprint
    doc = module.load(root)
    if change == 'automatic_answer':
        doc['questions'][0]['answer']['by'] = 'auto'
    else:
        doc['questions'][0]['title'] = '合成范围已变更'
    module.save(root, doc)
    result = coverage.recover(root)
    assert not result['complete']
    pending = next(item for item in result['items'] if item['item_id'] == 'ITEM-02')
    assert pending['status'] == 'pending'
    assert '范围决定失效' in pending['reason']


@pytest.mark.parametrize('objects', ['ambiguous', 'alias_only'])
def test_no_ledger_never_guesses_ambiguous_or_alias_mapping(migration_project, objects):
    _manager, _pid, root, coverage = migration_project
    path = root / 'ontology/object/item_b.md'
    target = root / ('ontology/object/nested/item_b.md' if objects == 'ambiguous' else 'ontology/object/alias.md')
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(path.read_bytes())
    if objects == 'alias_only':
        path.unlink()
    result = coverage.recover(root)
    assert not result['complete']
    assert next(item for item in result['items'] if item['item_id'] == 'ITEM-02')['status'] == 'pending'


def test_recovery_rejects_stale_revision_without_writing_evidence(migration_project):
    _manager, _pid, root, coverage = migration_project
    (root / coverage.research_review.REVIEW_FILE).unlink()
    with pytest.raises(ValueError, match='来源版本已变化'):
        coverage.recover(root, expected_revision='synthetic-stale')
    assert not (root / coverage.LEDGER).exists()
    assert not (root / coverage.research_review.REVIEW_FILE).exists()


def test_source_changed_during_recovery_cannot_leave_valid_evidence(migration_project, monkeypatch):
    _manager, _pid, root, coverage = migration_project
    (root / coverage.research_review.REVIEW_FILE).unlink()
    checker = contracts.for_project(root).load('research_checker')
    check = checker.run_check

    def changing_check(target):
        result = check(target)
        with (target / 'research/report.md').open('a', encoding='utf-8') as stream:
            stream.write('\n合成并发修改。\n')
        return result

    monkeypatch.setattr(checker, 'run_check', changing_check)
    with pytest.raises(ValueError, match='来源在恢复核验期间变化'):
        coverage.recover(root)
    assert not (root / coverage.LEDGER).exists()
    assert not coverage.research_review.accepted(root)


@pytest.mark.parametrize('changed', ['object', 'decision', 'ledger'])
def test_sync_rejects_concurrent_business_changes(migration_project, monkeypatch, changed):
    _manager, _pid, root, coverage = migration_project
    assert coverage.save(root)['complete']
    ledger = root / coverage.LEDGER
    before = ledger.read_bytes()
    entry = coverage._entry

    def changing_entry(target, candidate, stored, objects):
        result = entry(target, candidate, stored, objects)
        if candidate['item_id'] == 'ITEM-02':
            if changed == 'object':
                with (target / 'ontology/object/item_b.md').open('a', encoding='utf-8') as stream:
                    stream.write('\n合成并发修改。\n')
            elif changed == 'decision':
                _decision(target)
            else:
                data = json.loads(ledger.read_text(encoding='utf-8'))
                data['items']['ITEM-02'] = {'status': 'pending'}
                ledger.write_text(json.dumps(data), encoding='utf-8')
        return result

    monkeypatch.setattr(coverage, '_entry', changing_entry)
    with pytest.raises(ValueError, match='核验期间变化'):
        coverage.save(root)
    if changed != 'ledger':
        assert ledger.read_bytes() == before
    else:
        assert json.loads(ledger.read_text(encoding='utf-8'))['items']['ITEM-02'] == {'status': 'pending'}


@pytest.mark.parametrize('report', [
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| invalid separator |\n| ITEM-01 | item_a | 对象 |',
    '# 业务项清单\n\n旧格式清单尚未转换',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- |\n| ITEM-01 | item_a | 非法分类 |',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| - |',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | | --- |',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | : | --- |',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- | --- |',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 | 分类 |\n| --- | --- | --- | --- |',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- |\n| ITEM-01 | item_a | 对象 | extra |',
    '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n| --- | --- | --- |\n| ITEM-01 | item_a |',
])
def test_malformed_candidates_cannot_be_treated_as_empty(migration_project, report):
    _manager, _pid, root, coverage = migration_project
    (root / 'research/report.md').write_text(report, encoding='utf-8')
    assert coverage.status(root)['reason'] == 'invalid_coverage'
    with pytest.raises(ValueError):
        coverage.recover(root)
    assert not (root / coverage.LEDGER).exists()


@pytest.mark.parametrize('separator', ['| --- | --- | --- |', '| :--- | ---: | :---: |', '| - | - | - |'])
def test_valid_empty_candidate_table_keeps_no_candidate_path(migration_project, separator):
    _manager, _pid, root, coverage = migration_project
    (root / 'research/report.md').write_text(
        '# 业务项清单\n\n| 业务项ID | 业务项名称 | 分类 |\n' + separator + '\n', encoding='utf-8')
    expected = {'applicable': False, 'complete': True, 'reason': 'no_candidates', 'items': []}
    before = _objects(root)
    assert coverage.status(root) == expected
    assert coverage.recover(root) == expected
    assert not (root / coverage.LEDGER).exists()
    assert _objects(root) == before


def test_candidate_table_keeps_escaped_pipes_and_extra_columns(migration_project):
    _manager, _pid, _root, coverage = migration_project
    rows = coverage._candidate_rows(
        '| 业务项ID | 业务项名称 | 分类 | 说明 |\n| --- | :---: | --- | --- |\n'
        '| ITEM-01 | item_a | 对象 | 合成 A\\|B |\n')
    assert rows == [{'业务项ID': 'ITEM-01', '业务项名称': 'item_a', '分类': '对象', '说明': '合成 A|B'}]


@pytest.mark.parametrize('entry_point', ['import_zip', 'import_transfer_zip'])
def test_import_whitelists_ledger_but_not_acceptance_or_runtime(migration_project, tmp_path, entry_point):
    manager, pid, root, coverage = migration_project
    assert coverage.save(root)['complete']
    original = (root / coverage.LEDGER).read_bytes()
    archive = manager.export_zip(pid, 'workspace', tmp_path / 'synthetic-import.zip')
    with zipfile.ZipFile(archive, 'a') as output:
        output.writestr('.ontology-state/research-review.json', '{"status":"passed","synthetic":true}')
        output.writestr('.ontology-state/lock-extract-object.json', '{}')
        output.writestr('.onto/run/synthetic-marker.json', '{}')
    if entry_point == 'import_zip':
        imported = manager.import_zip('project_beta', archive, owner='operator_b')
    else:
        imported = manager.import_transfer_zip(archive, owner='operator_b', name='project_beta')
    restored = manager.project_root(imported['id'])
    assert (restored / coverage.LEDGER).read_bytes() == original
    assert not (restored / '.ontology-state/research-review.json').exists()
    assert not (restored / '.ontology-state/lock-extract-object.json').exists()
    assert not (restored / '.onto/run/synthetic-marker.json').exists()
    imported_coverage = contracts.for_project(restored).load('object_coverage')
    assert not imported_coverage.status(restored)['complete']
    assert imported_coverage.recover(restored)['complete']


def test_recovery_rejects_linked_state_directory_without_touching_target(migration_project, tmp_path):
    _manager, _pid, root, coverage = migration_project
    state = root / '.ontology-state'
    state.rename(root / '.synthetic-state-backup')
    outside = tmp_path / 'synthetic-state'
    outside.mkdir()
    state.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='符号链接'):
        coverage.recover(root)
    assert not list(outside.iterdir())
    assert not (root / coverage.LEDGER).exists()


@pytest.mark.parametrize('missing_checker', [False, True])
def test_pinned_recovery_keeps_project_checker_and_installs_command_guide(
        migration_project, tmp_path, missing_checker):
    manager, pid, root, _coverage = migration_project
    source = tmp_path / 'synthetic-legacy-core'
    shutil.copytree(contracts._image_scripts().parent, source, ignore=shutil.ignore_patterns('__pycache__'))
    version = contracts.default().load('research_review').CHECKER_VERSION
    review = source / 'scripts/research_review.py'
    review.write_text(review.read_text(encoding='utf-8').replace(
        f'CHECKER_VERSION = {version}', f'CHECKER_VERSION = {version - 1}'), encoding='utf-8')
    command = source / 'commands/ontology-extract-object.md'
    command.write_text('# Synthetic legacy extraction command\n', encoding='utf-8')
    (source / 'OBJECT_COVERAGE_RECOVERY.md').unlink()
    if missing_checker:
        (source / 'scripts/research_checker.py').unlink()
    staged = tmp_path / 'synthetic-legacy-staged'
    builtin.stage(source, staged)
    library = pin_research_contract(manager, pid, tmp_path, source=staged)
    coverage = library.load('object_coverage')
    assert (root / '.claude/OBJECT_COVERAGE_RECOVERY.md').is_file()
    installed_command = (root / '.claude/commands/ontology-extract-object.md').read_text(encoding='utf-8')
    assert 'OBJECT_COVERAGE_RECOVERY.md' in installed_command.splitlines()[0]
    assert 'Synthetic legacy extraction command' in installed_command
    assert library.load('research_review').CHECKER_VERSION == version - 1
    (root / coverage.research_review.REVIEW_FILE).unlink()
    if missing_checker:
        with pytest.raises(ValueError, match='未装配资料检查器'):
            coverage.recover(root)
        assert not (root / coverage.LEDGER).exists()
    else:
        assert coverage.recover(root)['complete']
        assert library.load('research_review').accepted(root)
        assert not contracts.default().load('research_review').accepted(root)
    assert manager.packs.assembler.verify((root / '.claude').resolve()) == []
