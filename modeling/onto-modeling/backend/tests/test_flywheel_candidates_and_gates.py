# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Comprehensive backend tests for Milestone 3 deliverables M-06, M-07, M-08, M-09, M-11."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from app.services import eval_client, hub_packages, publish_checks
from app.services.flywheel import candidates, grants, patterns, release_gates, service, store
from app.services.workspace import WorkspaceError, _git
from tests.publish_fixtures import VALID_OBJECT_MD
from tests.test_flywheel import (
    PACKAGE,
    SUBJECT,
    act,
    env,  # noqa: F401
    run_of,
    settings,
    sync,
)


def _write_candidate_meta(root: Path, meta: dict) -> None:
    path = root / '.ontology-state' / 'flywheel-candidate.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')


# ---- M-06: 候选快照不改写 association.json、本地越界自检、补丁重放 ----


def test_m06_snapshot_publish_leaves_association_and_maintain_untouched(env):
    pid, root = env['pid'], env['root']
    before_assoc = hub_packages.association(pid, SUBJECT)
    assert before_assoc['release_id'] == 'release_one'

    receipt = hub_packages.publish_content(
        env['manager'], pid, root, 'flywheel-cand-demo-1', 'user-token', SUBJECT,
        allow_unbound=False, kind='evaluation_snapshot', author='operator_a',
        candidate_key='flywheel-cand-demo-1',
    )
    assert receipt['status'] == 'committed'
    assert receipt['kind'] == 'evaluation_snapshot'

    # association.json 完全不变，候选回执另存 candidates/<key>.json
    after_assoc = hub_packages.association(pid, SUBJECT)
    assert after_assoc == before_assoc
    cand_receipt = hub_packages.candidate_receipt_path(pid, 'flywheel-cand-demo-1')
    assert cand_receipt.is_file()

    # maintain() 跳过快照回执，不覆盖 association.json
    hub_packages.maintain(env['manager'])
    assert hub_packages.association(pid, SUBJECT)['release_id'] == 'release_one'


def test_m06_local_scope_self_check_and_patch_reapply_in_worktree(env):
    root = env['root']
    assert candidates.workspace_to_package_path('ontology/object/order_demo.md') == 'objects/order_demo.md'
    assert candidates.workspace_to_package_path('ontology/operation/op_demo.md') == 'operations/op_demo.md'
    assert candidates.workspace_to_package_path('ontology/metric/m_demo.md') == 'metrics/m_demo.md'
    assert candidates.workspace_to_package_path('ontology/index.md') == 'index.md'

    # 合法：只改声明单元 + 索引文件（豁免）
    ok = candidates.check_local_scope(
        ['ontology/object/object_a.md', 'ontology/object/index.md'],
        [{'path': 'objects/object_a.md', 'section': '对象描述'}],
    )
    assert ok['ok'] is True and ok['changed_package_paths'] == ['objects/object_a.md']

    # 越界：修改了未声明文件
    oos = candidates.check_local_scope(
        ['ontology/object/object_a.md', 'ontology/rule/rule_extra.md'],
        [{'path': 'objects/object_a.md'}],
    )
    assert oos['ok'] is False and oos['code'] == 'rejected_scope'
    assert oos['out_of_scope'] == ['rules/rule_extra.md']

    # 超上限：>3 个非索引文件
    too_many = candidates.check_local_scope(
        ['ontology/object/a.md', 'ontology/object/b.md', 'ontology/object/c.md', 'ontology/object/d.md'],
        [{'path': 'objects/a.md'}, {'path': 'objects/b.md'}, {'path': 'objects/c.md'}, {'path': 'objects/d.md'}],
    )
    assert too_many['ok'] is False and too_many['code'] == 'rejected_scope'

    # 无实质修改（仅索引文件）
    empty = candidates.check_local_scope(['ontology/object/index.md'], [{'path': 'objects/object_a.md'}])
    assert empty['ok'] is False and empty['code'] == 'no_changes'

    # 补丁保存并在 detached git worktree 的 base_commit 上重放成功
    base_commit = _git(root, 'rev-parse', 'HEAD').strip()
    target_file = root / 'ontology/object/object_a.md'
    target_file.write_text(VALID_OBJECT_MD + '\n- 合成增量规则：状态为归档时不可修改。\n', encoding='utf-8')
    patch_info = candidates.save_patch(root, 'cand_patch_test', base_commit)
    # 恢复工作区后，在 detached worktree 上重放补丁
    _git(root, 'checkout', '--', 'ontology/object/object_a.md')
    assert '合成增量规则' not in target_file.read_text(encoding='utf-8')
    with candidates.temporary_worktree(root, base_commit) as wt:
        candidates.apply_patch(wt, root / patch_info['patch_path'])
        assert '合成增量规则' in (wt / 'ontology/object/object_a.md').read_text(encoding='utf-8')


# ---- M-09: 模式材料包缓存按 pack_revision 刷新且不入 git ----


def test_m09_pattern_pack_cached_by_revision_and_gitignored(env, monkeypatch):
    root = env['root']
    calls = []
    revision = {'rev': 1}

    def fake_pack(cred, pattern_id):
        calls.append(pattern_id)
        return {
            'pack_revision': revision['rev'],
            'pattern': {'pattern_id': pattern_id, 'name': '指标口径缺失', 'scope': 'metrics', 'guideline': '补齐口径'},
            'training_cases': [{'case_id': 'c1', 'question': '合成问题'}],
            'sealed_counts': {'gate': 3, 'test': 5, 'holdout': 4},
            'lessons': [{'lesson_id': 'l1', 'outcome': 'not_adopted', 'summary': '上次未覆盖边界'}],
            'blocked': [],
        }

    monkeypatch.setattr(eval_client, 'pattern_pack', fake_pack)
    rel1, pack1 = patterns.fetch_pack(root, 'user-token', 'pat_demo_1', expected_revision=1)
    assert rel1 == '.ontology-state/eval-service/patterns/pat_demo_1.json'
    assert pack1['pack_revision'] == 1 and len(calls) == 1
    # 相同 pack_revision 命中缓存，不再请求评测服务
    rel2, pack2 = patterns.fetch_pack(root, 'user-token', 'pat_demo_1', expected_revision=1)
    assert rel2 == rel1 and pack2['pack_revision'] == 1 and len(calls) == 1
    # 修订号变化后重新拉取并覆盖缓存
    revision['rev'] = 2
    _, pack3 = patterns.fetch_pack(root, 'user-token', 'pat_demo_1', expected_revision=2)
    assert pack3['pack_revision'] == 2 and len(calls) == 2
    # 文件位于 .ontology-state/（被 git 忽略，不污染版本历史）
    assert _git(root, 'status', '--porcelain', '--', '.ontology-state').strip() == ''


# ---- M-07 & M-08: 完整「模式 → 候选快照 → 恢复工作区 → 采纳 → 合并门禁 → 正式发布 → 合入工作区」闭环 ----


def _install_pattern_eval_stub(monkeypatch, *, gate_verdict='pass', recommendation='adopt', bisect=False):
    state = {
        'patterns': [
            {
                'pattern_id': 'pat_alpha',
                'name': '对象口径缺失',
                'scope': 'objects/object_a.md',
                'category': 'A',
                'status': 'active',
                'counts': {'training': 2, 'gate': 3, 'test': 4},
                'rejected_streak': 0,
                'open_candidate_id': None,
            }
        ],
        'candidates': {},
        'gates': {},
        'submitted_subsets': [],
        'bound_releases': [],
        'cand_seq': 0,
        'gate_seq': 0,
    }

    monkeypatch.setattr(eval_client, 'patterns', lambda cred, oid, status='active': {'items': list(state['patterns'])})
    monkeypatch.setattr(eval_client, 'gate_set', lambda cred, oid: {'exists': True, 'counts': {'gate': 5, 'holdout': 4}})
    monkeypatch.setattr(
        eval_client,
        'pattern_pack',
        lambda cred, pid: {
            'pack_revision': 1,
            'pattern': {'pattern_id': pid, 'name': '对象口径缺失', 'guideline': '只修改目标对象一处'},
            'training_cases': [{'case_id': 'tc_1', 'question': '合成训练题'}],
            'sealed_counts': {'gate': 3, 'test': 4, 'holdout': 4},
            'lessons': [],
            'blocked': [],
        },
    )

    def submit_candidate(cred, body):
        state['cand_seq'] += 1
        cid = f"cand_{state['cand_seq']}"
        record = {
            'candidate_id': cid,
            'status': 'checking',
            'request_id': body['request_id'],
            'snapshot_release_id': body['snapshot_release_id'],
            'snapshot_digest': body['snapshot_digest'],
            'declared_units': body['declared_units'],
            'static_checks': body['static_checks'],
            'recommendation': recommendation,
        }
        state['candidates'][cid] = record
        return dict(record)

    def get_candidate(cred, cid):
        return dict(state['candidates'][cid])

    def decide_candidate(cred, cid, *, request_id, decision, reason=''):
        rec = state['candidates'][cid]
        rec['status'] = 'adopted' if decision == 'adopt' else 'not_adopted'
        rec['decision'] = {'decision': decision, 'reason': reason}
        return dict(rec)

    def create_release_gate(cred, body):
        state['gate_seq'] += 1
        gid = f"rg_{state['gate_seq']}"
        rec = {
            'release_gate_id': gid,
            'status': 'bisect_needed' if bisect else 'running',
            'verdict': '' if bisect else gate_verdict,
            'candidate_ids': list(body['candidate_ids']),
            'snapshot_release_id': body['snapshot_release_id'],
            'snapshot_digest': body['snapshot_digest'],
            'static_checks': body['static_checks'],
        }
        if bisect:
            rec['bisect'] = {
                'subsets': [
                    {'subset_id': 'sub_left', 'candidate_ids': body['candidate_ids'][:1]},
                    {'subset_id': 'sub_right', 'candidate_ids': body['candidate_ids'][1:]},
                ]
            }
        state['gates'][gid] = rec
        return dict(rec)

    def get_release_gate(cred, gid):
        return dict(state['gates'][gid])

    def submit_subset(cred, gid, subset_id, *, request_id, snapshot_release_id, snapshot_digest):
        state['submitted_subsets'].append((gid, subset_id, snapshot_release_id))
        return {'subset_id': subset_id, 'snapshot_release_id': snapshot_release_id}

    def decide_gate(cred, gid, *, request_id, decision, reason):
        rec = state['gates'][gid]
        rec['decision'] = {'decision': decision, 'reason': reason}
        rec['status'] = 'failed' if decision == 'reject' else 'ready'
        return dict(rec)

    def bind_release(cred, gid, *, request_id, release_id, release_digest):
        state['bound_releases'].append((gid, release_id, release_digest))
        state['gates'][gid]['status'] = 'released'
        return {'release_gate_id': gid, 'release_id': release_id}

    monkeypatch.setattr(eval_client, 'submit_candidate', submit_candidate)
    monkeypatch.setattr(eval_client, 'get_candidate', get_candidate)
    monkeypatch.setattr(eval_client, 'decide_candidate', decide_candidate)
    monkeypatch.setattr(eval_client, 'create_release_gate', create_release_gate)
    monkeypatch.setattr(eval_client, 'get_release_gate', get_release_gate)
    monkeypatch.setattr(eval_client, 'submit_release_gate_subset', submit_subset)
    monkeypatch.setattr(eval_client, 'decide_release_gate', decide_gate)
    monkeypatch.setattr(eval_client, 'bind_release_gate_release', bind_release)
    return state


def test_m07_m08_end_to_end_pattern_candidate_gate_and_formal_release(env, monkeypatch):
    stub = _install_pattern_eval_stub(monkeypatch, gate_verdict='pass', recommendation='adopt')
    monkeypatch.setattr(candidates, 'CANDIDATE_POLL_SECONDS', 0)
    monkeypatch.setattr(release_gates, 'GATE_POLL_SECONDS', 0)
    monkeypatch.setattr(service, 'PATTERN_SYNC_SECONDS', 0)

    root, pid = env['root'], env['pid']
    # 1. 首次同步发现活跃失败模式 + 门禁集 → 切换到 pattern 模式并建 FW-001
    view = sync(env)
    assert view['mode'] == 'pattern'
    assert len(view['patterns']) == 1 and view['patterns'][0]['pattern_id'] == 'pat_alpha'
    fw1 = run_of(view, 'FW-001')
    assert fw1['kind'] == 'pattern' and fw1['status'] == 'waiting_optimize'

    # 2. 确认生成候选 → 下发 /ontology-evolution --pattern <pack>
    assert act(env, 'FW-001', 'optimize').status_code == 200
    assert env['assistant'].sent[-1][0] == '/ontology-evolution --pattern .ontology-state/eval-service/patterns/pat_alpha.json'

    # 助手修改声明的单个对象并写 flywheel-candidate.json
    (root / 'ontology/object/object_a.md').write_text(
        VALID_OBJECT_MD + '\n- 合成业务口径：已确认单据按结算日期汇总。\n', encoding='utf-8'
    )
    _write_candidate_meta(root, {
        'pattern_id': 'pat_alpha',
        'item_ids': ['it_1'],
        'declared_units': [{'path': 'ontology/object/object_a.md', 'section': '对象描述'}],
        'summary': '补齐单据结算日期汇总口径',
    })
    env['assistant'].finish()

    # 3. 同步收尾：发布候选快照（不改 association.json）、恢复工作区、提交 POST /candidates
    view = sync(env, reconcile=False)
    fw1 = run_of(view, 'FW-001')
    assert fw1['status'] == 'candidate_verifying'
    assert hub_packages.association(pid, SUBJECT)['release_id'] == 'release_one'
    # 工作区已恢复至基础版本，不包含候选修改
    assert '合成业务口径' not in (root / 'ontology/object/object_a.md').read_text(encoding='utf-8')
    assert (root / fw1['candidate']['patch_path']).is_file()

    # 4. 评测验证完成 → awaiting_adoption → 人工采纳
    cid = fw1['candidate']['candidate_id']
    stub['candidates'][cid]['status'] = 'awaiting_decision'
    view = sync(env, reconcile=False)
    assert run_of(view, 'FW-001')['status'] == 'awaiting_adoption'

    adopt_resp = act(env, 'FW-001', 'candidate-decision', decision='adopt', reason='验证指标提升')
    assert adopt_resp.status_code == 200, adopt_resp.text
    assert run_of(adopt_resp.json(), 'FW-001')['status'] == 'adopted'

    # 5. 开启 publish=True（each 模式）后同步 → 自动合并补丁、发门禁快照、提交 POST /release-gates
    settings(env, publish=True)
    view = sync(env, reconcile=False)
    rel_run = next(r for r in view['runs'] if r['kind'] == 'release')
    assert rel_run['status'] == 'release_gating'
    gid = rel_run['release_gate']['release_gate_id']
    gated_digest = rel_run['release_gate']['snapshot_digest']

    # 6. 发布门禁返回 ready (verdict=pass) → 自动按同一内容发布正式版本、绑定门禁、补丁合入工作区
    stub['gates'][gid]['status'] = 'ready'
    stub['gates'][gid]['verdict'] = 'pass'
    view = sync(env, reconcile=False)
    rel_run = run_of(view, rel_run['id'])
    assert rel_run['status'] == 'released'
    assert rel_run['target_version']
    # 正式版本已更新 association.json，且工作区已合入补丁
    assert hub_packages.association(pid, SUBJECT)['release_id'] == rel_run['published_release_id']
    assert '合成业务口径' in (root / 'ontology/object/object_a.md').read_text(encoding='utf-8')
    # 绑定门禁调用收到正式发布 ID 与正式发布包 digest，且合入后文件内容与门禁快照同源
    assert len(stub['bound_releases']) == 1
    assert stub['bound_releases'][0][0] == gid
    assert stub['bound_releases'][0][1] == rel_run['published_release_id']
    assert stub['bound_releases'][0][2] == store.find(store.load(pid, SUBJECT), rel_run['id'])['published_digest']
    assert gated_digest
    assert run_of(view, 'FW-001')['status'] == 'released'


def test_m08_missing_candidate_meta_turns_no_changes_and_restores_workspace(env, monkeypatch):
    _install_pattern_eval_stub(monkeypatch)
    root = env['root']
    sync(env)
    assert act(env, 'FW-001', 'optimize').status_code == 200
    (root / 'ontology/object/object_a.md').write_text(VALID_OBJECT_MD + '\n- 未写清单的改动\n', encoding='utf-8')
    # 不写 flywheel-candidate.json
    env['assistant'].finish()
    view = sync(env, reconcile=False)
    fw1 = run_of(view, 'FW-001')
    assert fw1['status'] == 'blocked' and fw1['reason'] == 'no_changes'
    assert '未写清单的改动' not in (root / 'ontology/object/object_a.md').read_text(encoding='utf-8')


def test_m09_pattern_pack_and_candidate_meta_sync_with_assistant_copy(env, monkeypatch):
    """Pattern pack flows main -> assistant changeset copy, and flywheel-candidate.json flows copy -> main."""
    from app.kernel.changesets import worktree as changeset_worktree

    _install_pattern_eval_stub(monkeypatch)
    root = env['root']
    copy = changeset_worktree.copy_path(root)
    (copy / '.ontology-state').mkdir(parents=True, exist_ok=True)
    # Stale output in assistant copy must be cleared before starting a new pattern run
    stale = copy / '.ontology-state' / 'flywheel-candidate.json'
    stale.write_text('{"stale": true}', encoding='utf-8')

    sync(env)
    assert act(env, 'FW-001', 'optimize').status_code == 200
    assert not stale.exists()
    synced_pack = copy / '.ontology-state' / 'eval-service' / 'patterns' / 'pat_alpha.json'
    assert synced_pack.is_file()

    # Assistant writes flywheel-candidate.json inside its isolated copy -> collect_state brings it back to main
    stale.write_text(json.dumps({'pattern_id': 'pat_alpha', 'declared_units': [{'path': 'objects/object_a.md'}]}), encoding='utf-8')
    collected = changeset_worktree.collect_state(root, copy)
    assert 'flywheel-candidate.json' in collected
    assert candidates.read_candidate_meta(root)['pattern_id'] == 'pat_alpha'


def test_m07_batch_bisect_and_culprit_return_and_unit_overlap(env, monkeypatch):
    stub = _install_pattern_eval_stub(monkeypatch, bisect=True)
    monkeypatch.setattr(release_gates, 'GATE_POLL_SECONDS', 0)
    root, pid = env['root'], env['pid']
    # 添加第二个合法对象，制造两个互不重叠的已采纳候选 + 一个重叠候选
    (root / 'ontology/object/object_b.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_b'), encoding='utf-8'
    )
    _git(root, 'add', '-A')
    _git(root, 'commit', '-qm', 'add object_b')
    publish_checks.run_and_record(root)
    base_commit = _git(root, 'rev-parse', 'HEAD').strip()

    # 构造两个互不重叠的补丁
    (root / 'ontology/object/object_a.md').write_text(VALID_OBJECT_MD + '\n- 补丁一\n', encoding='utf-8')
    p1 = candidates.save_patch(root, 'cand_b1', base_commit)
    _git(root, 'checkout', '--', 'ontology/object/object_a.md')

    (root / 'ontology/object/object_b.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_b') + '\n- 补丁二\n', encoding='utf-8'
    )
    p2 = candidates.save_patch(root, 'cand_b2', base_commit)
    _git(root, 'checkout', '--', 'ontology/object/object_b.md')

    with store.update(pid, SUBJECT) as st:
        st['mode'] = 'pattern'
        st['settings']['release_batch'] = 'batch'
        st['settings']['release_batch_size'] = 2
        r1 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_1', base_release_id='release_one',
            adopted_at=time.time() - 30,
            candidate={'candidate_id': 'cand_1', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_a.md'}], **p1},
        )
        r2 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_2', base_release_id='release_one',
            adopted_at=time.time() - 20,
            candidate={'candidate_id': 'cand_2', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_b.md'}], **p2},
        )
        # 第三个与 r1 改动单元重叠 → 应被退回 unit_overlap
        r3 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_3', base_release_id='release_one',
            adopted_at=time.time() - 10,
            candidate={'candidate_id': 'cand_3', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_a.md'}], **p1},
        )
        r1_id, r2_id, r3_id = r1['id'], r2['id'], r3['id']

    # 同步自动发起批量门禁，stub 立即返回 bisect_needed，建模侧自动回填两个子集快照
    view = sync(env, reconcile=False)
    assert run_of(view, r3_id)['status'] == 'returned' and run_of(view, r3_id)['reason'] == 'unit_overlap'
    rel_run = next(r for r in view['runs'] if r['kind'] == 'release')
    assert rel_run['status'] == 'bisecting'
    assert len(stub['submitted_subsets']) == 2

    # 门禁定位 cand_1 为退化元凶 → r1 转 returned，r2 回到待发布队列（清除 release_run_id）
    gid = rel_run['release_gate']['release_gate_id']
    stub['gates'][gid]['status'] = 'failed'
    stub['gates'][gid]['located'] = ['cand_1']
    view = sync(env, reconcile=False)
    assert run_of(view, rel_run['id'])['status'] == 'failed'
    assert run_of(view, r1_id)['status'] == 'returned' and run_of(view, r1_id)['reason'] == 'release_gate_culprit'
    st_after = store.load(pid, SUBJECT)
    assert store.find(st_after, r2_id)['status'] == 'adopted'
    assert 'release_run_id' not in store.find(st_after, r2_id)


def test_m07_gate_hold_manual_override_and_workspace_merge_conflict_and_daily_limit(env, monkeypatch):
    stub = _install_pattern_eval_stub(monkeypatch, gate_verdict='reject')
    monkeypatch.setattr(release_gates, 'GATE_POLL_SECONDS', 0)
    root, pid = env['root'], env['pid']
    base_commit = _git(root, 'rev-parse', 'HEAD').strip()

    # 制作补丁，然后工作区另做冲突修改以触发 workspace_merge_conflict
    (root / 'ontology/object/object_a.md').write_text(
        VALID_OBJECT_MD.replace('合成业务对象，仅用于测试。', '候选门禁版本描述。'), encoding='utf-8'
    )
    p = candidates.save_patch(root, 'cand_conflict', base_commit)
    _git(root, 'checkout', '--', 'ontology/object/object_a.md')

    with store.update(pid, SUBJECT) as st:
        st['mode'] = 'pattern'
        r1 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_c', base_release_id='release_one',
            adopted_at=time.time() - 10,
            candidate={'candidate_id': 'cand_c', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_a.md'}], **p},
        )
        r1_id = r1['id']

    # 手动发起门禁，门禁返回 ready + verdict=reject → release_hold (gate_reject)
    batch_resp = env['client'].post(f'/api/v1/projects/{pid}/flywheel/release-batch', json={'run_ids': [r1_id]})
    assert batch_resp.status_code == 200, batch_resp.text
    rel_run = next(r for r in batch_resp.json()['runs'] if r['kind'] == 'release')
    gid = rel_run['release_gate']['release_gate_id']
    stub['gates'][gid]['status'] = 'ready'
    stub['gates'][gid]['verdict'] = 'reject'
    view = sync(env, reconcile=False)
    rel_run = run_of(view, rel_run['id'])
    assert rel_run['status'] == 'release_hold' and rel_run['reason'] == 'gate_reject'

    # 在工作区制造与候选补丁同一行的冲突修改
    (root / 'ontology/object/object_a.md').write_text(
        VALID_OBJECT_MD.replace('合成业务对象，仅用于测试。', '工作区人工冲突描述。'), encoding='utf-8'
    )
    _git(root, 'add', '-A')
    _git(root, 'commit', '-qm', 'conflicting workspace edit')

    # 用户本人登录执行 override → 正式版本发布到 Hub，工作区补丁合入冲突 → blocked(workspace_merge_conflict)
    override_resp = act(env, rel_run['id'], 'gate-decision', decision='override', reason='人工评估风险可控，强制放行')
    assert override_resp.status_code == 200, override_resp.text
    after = run_of(override_resp.json(), rel_run['id'])
    assert after['status'] == 'blocked' and after['reason'] == 'workspace_merge_conflict'
    assert after['published_release_id']
    # 工作区保留人工冲突修改（未损坏）
    assert '工作区人工冲突描述。' in (root / 'ontology/object/object_a.md').read_text(encoding='utf-8')

    # 每日候选上限达到后，新 pattern 运行保持 human_hold + reason='daily_candidate_limit'
    settings(env, optimize=True, max_candidates_per_day=5)
    with store.update(pid, SUBJECT) as st:
        st['daily_candidates'] = {'day': store._today(), 'count': 5}
        r_lim = store.new_run(
            st, kind='pattern', status='waiting_optimize', human_hold=False, reason='queued',
            pattern_id='pat_limit', base_release_id='release_one',
        )
        r_lim_id = r_lim['id']
    view_lim = sync(env, reconcile=False)
    assert run_of(view_lim, r_lim_id)['human_hold'] is True
    assert run_of(view_lim, r_lim_id)['reason'] == 'daily_candidate_limit'


# ---- M-11: Hub releases 透传门禁结论与包摘要推荐版本 ----


def test_m11_hub_releases_attaches_recommended_release_and_override(env, monkeypatch):
    def fake_hub_call(method, path, token, **kwargs):
        if '/releases?' in path:
            return {
                'items': [
                    {
                        'release_id': 'rel_1', 'version': '0.1.1',
                        'gate': {'decision': 'override', 'evidence_revision': 2, 'summary': '人工放行'},
                    },
                    {'release_id': 'rel_0', 'version': '0.1.0'},
                ],
                'total': 2,
            }
        if path == f'/api/packages/{PACKAGE}':
            return {'ontology_id': PACKAGE, 'recommended_release_id': 'rel_1', 'recommended_override': True}
        raise WorkspaceError('not found', 404)

    monkeypatch.setattr(hub_packages, 'call', fake_hub_call)
    listed = hub_packages.releases(env['pid'], SUBJECT, 'user-token')
    assert listed['recommended_release_id'] == 'rel_1'
    assert listed['recommended_override'] is True
    assert listed['releases'][0]['gate']['decision'] == 'override'


def test_pre_integration_candidate_inconclusive_waiting_auth_and_single_gate_reject(env, monkeypatch):
    stub = _install_pattern_eval_stub(monkeypatch, gate_verdict='reject', recommendation='inconclusive')
    monkeypatch.setattr(candidates, 'CANDIDATE_POLL_SECONDS', 0)
    monkeypatch.setattr(release_gates, 'GATE_POLL_SECONDS', 0)

    resumed_calls = []

    def fake_resume(cred, cid, refresh=''):
        resumed_calls.append(cid)
        stub['candidates'][cid]['status'] = 'test_running'
        return dict(stub['candidates'][cid])

    monkeypatch.setattr(eval_client, 'resume_candidate', fake_resume)

    root, pid = env['root'], env['pid']
    base_commit = _git(root, 'rev-parse', 'HEAD').strip()
    (root / 'ontology/object/object_a.md').write_text(
        VALID_OBJECT_MD + '\n- 合成测试改动：边界校验。\n', encoding='utf-8'
    )
    patch_info = candidates.save_patch(root, 'cand_pre', base_commit)
    _git(root, 'checkout', '--', 'ontology/object/object_a.md')

    # 1. Candidate waiting_auth -> auto-resumes when user is present; then inconclusive -> awaiting_adoption (never auto_adopt)
    stub['candidates']['cand_inc'] = {'candidate_id': 'cand_inc', 'status': 'waiting_auth', 'recommendation': None}
    with store.update(pid, SUBJECT) as st:
        st['mode'] = 'pattern'
        st['settings']['publish'] = True
        st['settings']['auto_adopt'] = True
        r_inc = store.new_run(
            st, kind='pattern', status='candidate_verifying', pattern_id='pat_inc', base_release_id='release_one',
            candidate={'candidate_id': 'cand_inc', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_a.md'}], 'checked_at': 0, **patch_info},
        )
        r_inc_id = r_inc['id']

    view = sync(env, reconcile=False)
    assert resumed_calls == ['cand_inc']
    assert run_of(view, r_inc_id)['status'] == 'candidate_verifying'

    stub['candidates']['cand_inc']['status'] = 'inconclusive'
    stub['candidates']['cand_inc']['recommendation'] = 'inconclusive'
    view = sync(env, reconcile=False)
    fw_inc = run_of(view, r_inc_id)
    assert fw_inc['status'] == 'awaiting_adoption'
    assert fw_inc['reason'] == 'inconclusive'
    assert fw_inc['human_hold'] is True

    # 2. Single-candidate release gate returning status='failed' + verdict='reject' + located=[] -> release_hold (gate_reject)
    with store.update(pid, SUBJECT) as st:
        st['settings']['publish'] = False
        r_sg = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_sg', base_release_id='release_one',
            adopted_at=time.time() - 10,
            candidate={'candidate_id': 'cand_sg', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_a.md'}], **patch_info},
        )
        r_sg_id = r_sg['id']

    batch_resp = env['client'].post(f'/api/v1/projects/{pid}/flywheel/release-batch', json={'run_ids': [r_sg_id]})
    assert batch_resp.status_code == 200, batch_resp.text
    rel_run = next(r for r in batch_resp.json()['runs'] if r['kind'] == 'release')
    gid = rel_run['release_gate']['release_gate_id']

    stub['gates'][gid]['status'] = 'failed'
    stub['gates'][gid]['verdict'] = 'reject'
    stub['gates'][gid]['located'] = []
    view = sync(env, reconcile=False)
    rel_after = run_of(view, rel_run['id'])
    assert rel_after['status'] == 'release_hold' and rel_after['reason'] == 'gate_reject'

    # 3. Once user rejects on eval side (decision='reject'), gate moves to failed and candidate becomes returned (no re-batch loop)
    stub['gates'][gid]['decision'] = {'decision': 'reject', 'reason': '确认退化，退回'}
    with store.update(pid, SUBJECT) as st:
        # Simulate another poll cycle from release_gating
        store.find(st, rel_run['id'])['status'] = 'release_gating'
        store.find(st, rel_run['id'])['release_gate']['checked_at'] = 0
    view = sync(env, reconcile=False)
    assert run_of(view, rel_run['id'])['status'] == 'failed'
    assert run_of(view, r_sg_id)['status'] == 'returned'
    assert run_of(view, r_sg_id)['reason'] == 'gate_rejected_by_user'


def test_m09_pattern_card_reflects_reviewed_lessons_from_list_summary(env, monkeypatch):
    """Flywheel pattern cards show guideline and reviewed lessons directly from GET /patterns summary."""
    stub = _install_pattern_eval_stub(monkeypatch)
    stub['patterns'][0]['guideline'] = '遵循通用规则修订准则'
    stub['patterns'][0]['lessons'] = [{
        'lesson_id': 'ls_demo_1',
        'outcome': 'rejected',
        'summary': '合成失败经验摘要',
        'rule_lesson': '先确认规则层级再修订，避免强行合并场景',
    }]

    view = sync(env)
    assert view['mode'] == 'pattern'
    assert len(view['patterns']) == 1
    card = view['patterns'][0]
    assert card['guideline'] == '遵循通用规则修订准则'
    assert len(card['lessons']) == 1
    assert card['lessons'][0]['lesson_id'] == 'ls_demo_1'
    assert card['lessons'][0]['rule_lesson'] == '先确认规则层级再修订，避免强行合并场景'


def test_m07_sequential_candidates_across_revert_commits_merge_in_same_batch(env, monkeypatch):
    """Two sequential candidates separated by `snapshots.restore` forward revert commits share the exact
    same `ontology/` git tree and must batch-merge cleanly instead of returning `base_commit_changed`,
    while a real ontology edit between candidates still triggers `base_commit_changed`."""
    from app.services.flywheel import snapshots

    stub = _install_pattern_eval_stub(monkeypatch, gate_verdict='pass', recommendation='adopt')
    monkeypatch.setattr(release_gates, 'GATE_POLL_SECONDS', 0)
    root, pid = env['root'], env['pid']

    # Add a second valid object so the two candidates touch disjoint units.
    (root / 'ontology/object/object_b.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_b'), encoding='utf-8'
    )
    _git(root, 'add', '-A')
    _git(root, 'commit', '-qm', 'add object_b for batch revert test')
    publish_checks.run_and_record(root)
    base_commit_1 = _git(root, 'rev-parse', 'HEAD').strip()

    # Candidate 1 edits object_a, writes a report, exports patch, then restores workspace via forward revert commit.
    (root / 'ontology/object/object_a.md').write_text(VALID_OBJECT_MD + '\n- 合成补丁一。\n', encoding='utf-8')
    (root / 'reports').mkdir(exist_ok=True)
    (root / 'reports/evolution-demo-1.md').write_text('# synthetic report\n', encoding='utf-8')
    snapshots.take(env['manager'], pid, 'chore: 候选 1 修订')
    p1 = candidates.save_patch(root, 'cand_seq_1', base_commit_1)
    restored = snapshots.restore(env['manager'], pid, base_commit_1, 'revert: 候选 1 恢复工作区')
    base_commit_2 = restored['commit']
    assert base_commit_2 != base_commit_1

    # Candidate 2 starts from the forward revert commit (same ontology/ tree), edits object_b, exports patch, restores.
    (root / 'ontology/object/object_b.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_b') + '\n- 合成补丁二。\n', encoding='utf-8'
    )
    snapshots.take(env['manager'], pid, 'chore: 候选 2 修订')
    p2 = candidates.save_patch(root, 'cand_seq_2', base_commit_2)
    snapshots.restore(env['manager'], pid, base_commit_2, 'revert: 候选 2 恢复工作区')

    # Candidate 3 built after a real ontology edit must still be rejected as base_commit_changed.
    (root / 'ontology/object/object_b.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_b') + '\n- 工作区人工改动。\n', encoding='utf-8'
    )
    real_edit = snapshots.take(env['manager'], pid, 'chore: 人工修改 ontology')
    base_commit_3 = real_edit['commit']
    (root / 'ontology/object/object_a.md').write_text(VALID_OBJECT_MD + '\n- 合成补丁三。\n', encoding='utf-8')
    p3 = candidates.save_patch(root, 'cand_seq_3', base_commit_3)
    snapshots.restore(env['manager'], pid, base_commit_1, 'revert: 恢复初始基线')

    with store.update(pid, SUBJECT) as st:
        st['mode'] = 'pattern'
        st['settings']['publish'] = True
        st['settings']['release_batch'] = 'batch'
        st['settings']['release_batch_size'] = 2
        r1 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_seq_1', base_release_id='release_one',
            adopted_at=time.time() - 30,
            candidate={'candidate_id': 'cand_seq_1', 'base_release_id': 'release_one', 'base_commit': base_commit_1,
                       'declared_units': [{'path': 'objects/object_a.md'}], **p1},
        )
        r2 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_seq_2', base_release_id='release_one',
            adopted_at=time.time() - 20,
            candidate={'candidate_id': 'cand_seq_2', 'base_release_id': 'release_one', 'base_commit': base_commit_2,
                       'declared_units': [{'path': 'objects/object_b.md'}], **p2},
        )
        r3 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_seq_3', base_release_id='release_one',
            adopted_at=time.time() - 10,
            candidate={'candidate_id': 'cand_seq_3', 'base_release_id': 'release_one', 'base_commit': base_commit_3,
                       'declared_units': [{'path': 'objects/object_c.md'}], **p3},
        )
        r1_id, r2_id, r3_id = r1['id'], r2['id'], r3['id']

    view = sync(env, reconcile=False)
    assert run_of(view, r3_id)['status'] == 'returned' and run_of(view, r3_id)['reason'] == 'base_commit_changed'
    rel_run = next(r for r in view['runs'] if r['kind'] == 'release')
    assert rel_run['status'] == 'release_gating'
    assert rel_run['release_gate']['candidate_ids'] == ['cand_seq_1', 'cand_seq_2']
    assert run_of(view, r1_id)['status'] == 'adopted'
    assert run_of(view, r2_id)['status'] == 'adopted'


def test_m07_multi_candidate_bisect_unlocated_fails_instead_of_single_candidate_release_hold(env, monkeypatch):
    """When a multi-candidate release gate finishes bisection as status='failed', verdict='reject', located=[],
    it must NOT masquerade as a single-candidate `release_hold (gate_reject)`; it transitions to failed
    (`bisect_unlocated`) and returns the batch candidates."""
    stub = _install_pattern_eval_stub(monkeypatch, bisect=True)
    monkeypatch.setattr(release_gates, 'GATE_POLL_SECONDS', 0)
    root, pid = env['root'], env['pid']
    (root / 'ontology/object/object_b.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_b'), encoding='utf-8'
    )
    _git(root, 'add', '-A')
    _git(root, 'commit', '-qm', 'add object_b for unlocated bisect test')
    publish_checks.run_and_record(root)
    base_commit = _git(root, 'rev-parse', 'HEAD').strip()

    (root / 'ontology/object/object_a.md').write_text(VALID_OBJECT_MD + '\n- 补丁A\n', encoding='utf-8')
    p1 = candidates.save_patch(root, 'cand_ul1', base_commit)
    _git(root, 'checkout', '--', 'ontology/object/object_a.md')
    (root / 'ontology/object/object_b.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_b') + '\n- 补丁B\n', encoding='utf-8'
    )
    p2 = candidates.save_patch(root, 'cand_ul2', base_commit)
    _git(root, 'checkout', '--', 'ontology/object/object_b.md')

    with store.update(pid, SUBJECT) as st:
        st['mode'] = 'pattern'
        st['settings']['publish'] = True
        st['settings']['release_batch'] = 'batch'
        st['settings']['release_batch_size'] = 2
        r1 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_ul1', base_release_id='release_one',
            adopted_at=time.time() - 20,
            candidate={'candidate_id': 'cand_ul1', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_a.md'}], **p1},
        )
        r2 = store.new_run(
            st, kind='pattern', status='adopted', pattern_id='pat_ul2', base_release_id='release_one',
            adopted_at=time.time() - 10,
            candidate={'candidate_id': 'cand_ul2', 'base_release_id': 'release_one', 'base_commit': base_commit,
                       'declared_units': [{'path': 'objects/object_b.md'}], **p2},
        )
        r1_id, r2_id = r1['id'], r2['id']

    view = sync(env, reconcile=False)
    rel_run = next(r for r in view['runs'] if r['kind'] == 'release')
    assert rel_run['status'] == 'bisecting'
    gid = rel_run['release_gate']['release_gate_id']

    # Remote finishes failed + reject + located=[] (e.g., subset failed or interaction regression)
    stub['gates'][gid]['status'] = 'failed'
    stub['gates'][gid]['verdict'] = 'reject'
    stub['gates'][gid]['located'] = []
    view = sync(env, reconcile=False)
    rel_after = run_of(view, rel_run['id'])
    assert rel_after['status'] == 'failed'
    assert rel_after['reason'] == 'bisect_unlocated'
    assert run_of(view, r1_id)['status'] == 'returned' and run_of(view, r1_id)['reason'] == 'bisect_unlocated'
    assert run_of(view, r2_id)['status'] == 'returned' and run_of(view, r2_id)['reason'] == 'bisect_unlocated'


def test_m07_manual_pattern_run_not_destroyed_by_background_round_without_hub_token(env, monkeypatch):
    """BUG-01: In default manual mode (no hub/eval delegation), background scheduler_loop must NOT call
    publish_and_submit without hub/eval credentials and destroy the assistant's finished edits. It must
    preserve workspace edits until the user's sync carries their login to publish & submit the snapshot."""
    from app.services.flywheel import background

    _install_pattern_eval_stub(monkeypatch, gate_verdict='pass', recommendation='adopt')
    monkeypatch.setattr(candidates, 'CANDIDATE_POLL_SECONDS', 0)
    monkeypatch.setattr(service, 'PATTERN_SYNC_SECONDS', 0)

    root, pid = env['root'], env['pid']
    view = sync(env)
    assert view['mode'] == 'pattern'
    assert view['settings']['publish'] is False
    assert act(env, 'FW-001', 'optimize').status_code == 200

    # Assistant finishes edits in manual mode
    (root / 'ontology/object/object_a.md').write_text(
        VALID_OBJECT_MD + '\n- 手动模式合成口径：状态为撤回时停止办理。\n', encoding='utf-8'
    )
    _write_candidate_meta(root, {
        'pattern_id': 'pat_alpha',
        'item_ids': ['it_manual_1'],
        'declared_units': [{'path': 'ontology/object/object_a.md', 'section': '对象描述'}],
        'summary': '补齐撤回状态办理口径',
    })
    env['assistant'].finish()

    # Background scheduler fires twice before user's browser polls — must NOT fail or restore workspace
    background.run_round(env['manager'], env['assistant'], reconcile=False)
    background.run_round(env['manager'], env['assistant'], reconcile=False)

    st = store.load(pid, SUBJECT)
    fw1_bg = store.find(st, 'FW-001')
    assert fw1_bg['status'] == 'optimizing'
    assert fw1_bg.get('reason') != 'hub_failed'
    assert '手动模式合成口径' in (root / 'ontology/object/object_a.md').read_text(encoding='utf-8')
    wait_notes = [h for h in fw1_bg.get('history') or [] if h.get('title') == '等待登录态发布候选快照']
    assert len(wait_notes) == 1

    # User's next sync brings their Hub/eval token -> publishes snapshot and submits candidate cleanly
    view = sync(env, reconcile=False)
    fw1 = run_of(view, 'FW-001')
    assert fw1['status'] == 'candidate_verifying'
    assert fw1['candidate']['candidate_id'] == 'cand_1'
    assert '手动模式合成口径' not in (root / 'ontology/object/object_a.md').read_text(encoding='utf-8')
    assert (root / fw1['candidate']['patch_path']).is_file()




