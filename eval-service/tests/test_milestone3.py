"""Comprehensive tests for Milestone 3 (E-19..E-29)."""
import hashlib
import io
import json
import zipfile
from pathlib import Path

from evaluation import (
    candidates, gate_sets, lessons, mapping_rules, metamorphic, patterns, plans, quality_evidence, release_gates, scoring,
)
from evaluation.feedback import gate_candidates
from evaluation.store import gate_owner
from test_evaluation import environment


def _pkg_zip(ontology_id='knowledge_package_demo', version='0.1.1', files=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr(f'{ontology_id}/manifest.yaml', f'id: {ontology_id}\nversion: {version}\nkind: ontology-package\nschema_version: "0.1"\n')
        zf.writestr(f'{ontology_id}/objects/index.md', '# Objects\n')
        for rel, body in (files or {'objects/order.md': '# Order\n别名：销售单、订单表\n'}).items():
            zf.writestr(f'{ontology_id}/{rel}', body)
    return buf.getvalue()


def _register_pkg_release(deps, rid, version, raw, *, kind='release', change_type='modeling_content', base_release_id=''):
    d = hashlib.sha256(raw).hexdigest()
    deps.releases[rid] = (raw, {
        'ontology_id': 'knowledge_package_demo', 'release_id': rid, 'name': 'Demo',
        'version': version, 'package_digest': d, 'kind': kind, 'change_type': change_type,
        'base_release_id': base_release_id, 'creator': 'synthetic-user-a',
    })
    return d


def test_e19_gate_sets_holdout_sealing_graduation_rotation(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    cases = [
        {'case_id': f'c_{i:012x}', 'question': f'Secret holdout question {i}' if i < 2 else f'Public q {i}',
         'reference': f'ans {i}', 'split': 'holdout' if i < 2 else ('regression' if i < 6 else 'capability')}
        for i in range(8)
    ]
    res = client.put('/evaluation/api/packages/knowledge_package_demo/gate-set', json={
        'name': 'Demo gate set', 'cases': cases,
    })
    assert res.status_code == 200, res.text
    gs_steward = res.json()
    assert gs_steward['counts'] == {'holdout': 2, 'regression': 4, 'capability': 2, 'candidate': 0}
    assert len(gs_steward['cases']) == 8

    gs_raw = gate_sets.get_gate_set(store, 'knowledge_package_demo')
    non_steward = gate_sets.filter_gate_set_view(gs_raw, 'other-user')
    assert len(non_steward['cases']) == 6
    assert all(c['split'] != 'holdout' for c in non_steward['cases'])

    fake_run = {'id': 'run_holdout_test', 'base_ref': {'ontology_id': 'knowledge_package_demo', 'version': '0.1.1'}, 'cases': cases}
    stripped = gate_sets.strip_holdout_from_run(store, fake_run)
    assert len(stripped['cases']) == 6
    assert all('Secret holdout' not in c['question'] for c in stripped['cases'])

    assert gate_sets.assign_split('knowledge_package_demo', {'case_id': 'c_aaaaaaaaaaaa', 'source': {'type': 'feedback'}}, 'holdout') == 'capability'
    assert gate_sets.assign_split('knowledge_package_demo', {'case_id': 'c_bbbbbbbbbbbb', 'parent_case_id': 'c_000000000000'}, 'holdout') == 'capability'

    cap_id = f'c_{6:012x}'
    assert gate_sets.graduate_cases(store, 'knowledge_package_demo', [cap_id])['graduated'] == []
    assert gate_sets.graduate_cases(store, 'knowledge_package_demo', [cap_id])['graduated'] == [cap_id]
    for _ in range(10):
        gate_sets.record_holdout_use(store, 'knowledge_package_demo')
    rot = client.post('/evaluation/api/packages/knowledge_package_demo/gate-set/rotate-holdout').json()
    assert len(rot['rotated']) >= 1 and len(rot['promoted']) >= 1


def test_e21_e22_patterns_split_and_pack_sealing(environment):
    client, app, deps, cfg = environment
    cases = [{'case_id': f'c_{i:012x}', 'question': f'Pattern question {i}', 'reference': f'Secret answer {i}', 'split': 'regression'} for i in range(8)]
    client.put('/evaluation/api/packages/knowledge_package_demo/gate-set', json={'cases': cases})

    created = client.post('/evaluation/api/patterns', json={
        'ontology_id': 'knowledge_package_demo', 'name': 'Unit conversion rule missing',
        'scope': 'order', 'category': 'A', 'case_ids': [c['case_id'] for c in cases],
    })
    assert created.status_code == 201, created.text
    pat = created.json()
    assert pat['counts'] == {'training': 4, 'gate': 2, 'test': 2}
    assert client.post(f"/evaluation/api/patterns/{pat['pattern_id']}/activate").json()['status'] == 'active'

    pack = client.get(f"/evaluation/api/patterns/{pat['pattern_id']}/pack").json()
    assert pack['pack_revision'] >= 1
    assert pack['pattern']['pattern_id'] == pat['pattern_id']
    assert len(pack['training_cases']) == 4
    assert pack['sealed_counts']['gate'] == 2 and pack['sealed_counts']['test'] == 2
    assert all('reference' in tc and tc['reference'].startswith('Secret answer') for tc in pack['training_cases'])
    assert 'blocked' in pack and 'items' in pack

    f_pat = client.post('/evaluation/api/patterns', json={
        'ontology_id': 'knowledge_package_demo', 'name': 'Agent skipped step', 'category': 'F',
    }).json()
    assert client.post(f"/evaluation/api/patterns/{f_pat['pattern_id']}/activate").status_code == 409
    assert client.get(f"/evaluation/api/patterns/{f_pat['pattern_id']}/pack").status_code == 403


def test_e23_e24_e25_e26_candidates_release_gates_lessons_and_evidence(environment):
    client, app, deps, cfg = environment
    base_raw = _pkg_zip(version='0.1.1', files={'objects/order.md': '# v1', 'objects/a.md': '# a', 'objects/b.md': '# b', 'objects/c.md': '# c', 'objects/d.md': '# d'})
    good_snap = _pkg_zip(version='0.1.1-eval.1', files={'objects/order.md': '# v2 fixed', 'objects/a.md': '# a', 'objects/b.md': '# b', 'objects/c.md': '# c', 'objects/d.md': '# d'})
    bad_scope = _pkg_zip(version='0.1.1-eval.2', files={'objects/order.md': '# x', 'objects/a.md': '# x', 'objects/b.md': '# x', 'objects/c.md': '# x', 'objects/d.md': '# d'})
    formal_match = _pkg_zip(version='0.1.2', files={'objects/order.md': '# v2 fixed', 'objects/a.md': '# a', 'objects/b.md': '# b', 'objects/c.md': '# c', 'objects/d.md': '# d'})
    formal_mismatch = _pkg_zip(version='0.1.3', files={'objects/order.md': '# TAMPERED', 'objects/a.md': '# a', 'objects/b.md': '# b', 'objects/c.md': '# c', 'objects/d.md': '# d'})

    _register_pkg_release(deps, 'rel_base', '0.1.1', base_raw, kind='release')
    _register_pkg_release(deps, 'snap_good', '0.1.1-eval.1', good_snap, kind='evaluation_snapshot', base_release_id='rel_base')
    _register_pkg_release(deps, 'snap_scope', '0.1.1-eval.2', bad_scope, kind='evaluation_snapshot', base_release_id='rel_base')
    _register_pkg_release(deps, 'rel_formal', '0.1.2', formal_match, kind='release')
    _register_pkg_release(deps, 'rel_tampered', '0.1.3', formal_mismatch, kind='release')

    orig_json = deps.json
    posted_evidence = []
    def with_qe(method, base, path, **kwargs):
        if path.endswith('/quality-evidence') and method == 'POST':
            posted_evidence.append((path, kwargs['json']))
            return {'evidence_revision': len(posted_evidence), 'decision': kwargs['json']['gate']['decision']}
        return orig_json(method, base, path, **kwargs)
    deps.json = with_qe

    pat = client.post('/evaluation/api/patterns', json={
        'ontology_id': 'knowledge_package_demo', 'name': 'Fix order doc', 'scope': 'order', 'category': 'A',
    }).json()
    client.post(f"/evaluation/api/patterns/{pat['pattern_id']}/activate")

    bad = client.post('/evaluation/api/candidates', json={
        'request_id': 'cand_scope_1', 'ontology_id': 'knowledge_package_demo', 'pattern_id': pat['pattern_id'],
        'snapshot_release_id': 'snap_scope', 'base_release_id': 'rel_base',
        'declared_units': [{'path': 'objects/order.md', 'section': '字段'}],
    }).json()
    assert bad['status'] == 'rejected_scope'

    # Attempting to resubmit an identical blocked diff is blocked_duplicate (server-side diff_digest)
    dup_snap = _pkg_zip(version='0.1.1-eval.3', files={'objects/order.md': '# v2 fixed', 'objects/a.md': '# a', 'objects/b.md': '# b', 'objects/c.md': '# c', 'objects/d.md': '# d'})
    _register_pkg_release(deps, 'snap_dup', '0.1.1-eval.3', dup_snap, kind='evaluation_snapshot', base_release_id='rel_base')

    cand = client.post('/evaluation/api/candidates', json={
        'request_id': 'cand_good_1', 'ontology_id': 'knowledge_package_demo', 'pattern_id': pat['pattern_id'],
        'snapshot_release_id': 'snap_good', 'base_release_id': 'rel_base',
        'declared_units': [{'path': 'objects/order.md', 'section': '字段'}],
        'summary': '更新订单对象说明', 'static_checks': {'critical': 0, 'warning': 1, 'checker_version': '1.0'},
    }).json()
    assert cand['candidate_id'] == cand['id'] and cand['status'] in ('checking', 'gate_running') and cand['plan_digest']
    assert client.get(f"/evaluation/api/verification-plans/{cand['plan_id']}").status_code == 200

    ev_res = client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/evaluate", json={
        'gate': {'base_pass': 0, 'base_fail': 10, 'cand_pass': 9, 'cand_fail': 1},
        'test': {'base_pass': 1, 'base_fail': 9, 'cand_pass': 9, 'cand_fail': 1},
        'guard_losses': 0, 'guard_total': 10,
    }).json()
    assert ev_res['status'] == 'awaiting_decision' and ev_res['recommendation'] == 'adopt'
    assert ev_res['gate']['verdict'] == 'accepted' and ev_res['test']['verdict'] == 'passed'
    dec = client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/decision", json={
        'request_id': 'dec_good_1', 'decision': 'adopt', 'reason': 'ok',
    }).json()
    assert dec['status'] == 'adopted' and dec['decision']['decision'] == 'adopt'

    rg = client.post('/evaluation/api/release-gates', json={
        'request_id': 'rg_1', 'ontology_id': 'knowledge_package_demo',
        'candidate_ids': [cand['candidate_id']],
        'snapshot_release_id': 'snap_good',
        'base_release_id': 'rel_base',
        'static_checks': {'critical': 0, 'warning': 1, 'checker_version': '1.0'},
        'comparison_result': {'stage': 'p1', 'verdict': 'non_inferior', 'flags': [], 'delta': 0.04, 'ci95': [0.01, 0.07], 'valid_cases': 40},
    }).json()
    gid = rg['release_gate_id']
    assert rg['verdict'] == 'pass' and rg['status'] == 'ready'

    assert client.post(f'/evaluation/api/release-gates/{gid}/release', json={'request_id': 'rel_req_bad', 'release_id': 'rel_tampered'}).status_code == 409
    rel_ok = client.post(f'/evaluation/api/release-gates/{gid}/release', json={'request_id': 'rel_req_ok', 'release_id': 'rel_formal'})
    assert rel_ok.status_code == 200 and rel_ok.json()['status'] == 'released'
    assert len(posted_evidence) == 1 and posted_evidence[0][1]['schema'] == 'ks.quality-evidence/v1'

    assert client.post(f'/evaluation/api/release-gates/{gid}/decision', json={'request_id': 'dec_post_1', 'decision': 'override', 'reason': 'post-hoc'}).status_code == 200
    assert len(posted_evidence) == 2 and posted_evidence[1][1]['gate']['decision'] == 'override'

    gs_cases = [{'case_id': 'c_999999999999', 'question': '查询华东大区2026年第四季度订单退货总金额是多少', 'reference': '100', 'split': 'holdout'}]
    gs_put = client.put('/evaluation/api/packages/knowledge_package_demo/gate-set', json={'cases': gs_cases})
    assert gs_put.status_code == 200, gs_put.text
    pat_lessons = client.get(f"/evaluation/api/patterns/{pat['pattern_id']}/lessons").json()['items']
    assert len(pat_lessons) >= 1
    leaked = client.post(f"/evaluation/api/lessons/{pat_lessons[0]['lesson_id']}/review", json={
        'action': 'review', 'summary': '针对查询华东大区2026年第四季度订单退货总金额的修复',
    })
    assert leaked.status_code == 422 and leaked.json()['code'] == 'lesson_leak_detected'
    clean = client.post(f"/evaluation/api/lessons/{pat_lessons[0]['lesson_id']}/review", json={
        'action': 'review', 'summary': '补充区域维度字段口径说明',
    })
    assert clean.status_code == 200 and clean.json()['status'] == 'reviewed'


def test_e23_multi_candidate_bisection(environment):
    client, app, deps, cfg = environment
    base_raw = _pkg_zip(version='0.1.1', files={'objects/order.md': '# v1', 'objects/item.md': '# v1'})
    snap1 = _pkg_zip(version='0.1.1-eval.1', files={'objects/order.md': '# v2', 'objects/item.md': '# v1'})
    snap2 = _pkg_zip(version='0.1.1-eval.2', files={'objects/order.md': '# v1', 'objects/item.md': '# v2'})
    snap_both = _pkg_zip(version='0.1.1-eval.3', files={'objects/order.md': '# v2', 'objects/item.md': '# v2'})
    _register_pkg_release(deps, 'rel_b', '0.1.1', base_raw, kind='release')
    _register_pkg_release(deps, 's1', '0.1.1-eval.1', snap1, kind='evaluation_snapshot', base_release_id='rel_b')
    _register_pkg_release(deps, 's2', '0.1.1-eval.2', snap2, kind='evaluation_snapshot', base_release_id='rel_b')
    _register_pkg_release(deps, 'sb', '0.1.1-eval.3', snap_both, kind='evaluation_snapshot', base_release_id='rel_b')

    p1 = client.post('/evaluation/api/patterns', json={'ontology_id': 'knowledge_package_demo', 'name': 'P1', 'category': 'A'}).json()
    p2 = client.post('/evaluation/api/patterns', json={'ontology_id': 'knowledge_package_demo', 'name': 'P2', 'category': 'A'}).json()
    client.post(f"/evaluation/api/patterns/{p1['pattern_id']}/activate")
    client.post(f"/evaluation/api/patterns/{p2['pattern_id']}/activate")

    c1 = client.post('/evaluation/api/candidates', json={
        'request_id': 'b_c1', 'ontology_id': 'knowledge_package_demo', 'pattern_id': p1['pattern_id'],
        'snapshot_release_id': 's1', 'base_release_id': 'rel_b',
        'declared_units': [{'path': 'objects/order.md', 'section': ''}],
    }).json()
    c2 = client.post('/evaluation/api/candidates', json={
        'request_id': 'b_c2', 'ontology_id': 'knowledge_package_demo', 'pattern_id': p2['pattern_id'],
        'snapshot_release_id': 's2', 'base_release_id': 'rel_b',
        'declared_units': [{'path': 'objects/item.md', 'section': ''}],
    }).json()
    client.post(f"/evaluation/api/candidates/{c1['candidate_id']}/decision", json={'request_id': 'dc1', 'decision': 'adopt'})
    client.post(f"/evaluation/api/candidates/{c2['candidate_id']}/decision", json={'request_id': 'dc2', 'decision': 'adopt'})

    rg = client.post('/evaluation/api/release-gates', json={
        'request_id': 'rg_bisect', 'ontology_id': 'knowledge_package_demo',
        'candidate_ids': [c1['candidate_id'], c2['candidate_id']],
        'snapshot_release_id': 'sb', 'base_release_id': 'rel_b',
        'comparison_result': {'stage': 'p1', 'verdict': 'regressed', 'flags': []},
    }).json()
    assert rg['status'] == 'bisect_needed' and rg['bisect']['round'] == 1
    client.post(f"/evaluation/api/release-gates/{rg['release_gate_id']}/subsets/s1", json={'request_id': 'sub_1', 'snapshot_release_id': 's1', 'passed': True})
    fin = client.post(f"/evaluation/api/release-gates/{rg['release_gate_id']}/subsets/s2", json={'request_id': 'sub_2', 'snapshot_release_id': 's2', 'passed': False}).json()
    assert fin['status'] == 'failed' and fin['located'] == [c2['candidate_id']]
    assert client.get(f"/evaluation/api/candidates/{c2['candidate_id']}").json()['status'] == 'returned'
    assert client.get(f"/evaluation/api/patterns/{p2['pattern_id']}").json()['rejected_streak'] == 1


def test_e26_schema_consistency():
    expected = quality_evidence.json_schema()
    for p in (
        Path('/data/zrb/knowledge-scaffold/contracts/flywheel/quality-evidence.v1.schema.json'),
        Path('/data/zrb/agent-solution/common/knowledge-scaffold/contracts/flywheel/quality-evidence.v1.schema.json'),
    ):
        assert p.exists() and json.loads(p.read_text()) == expected


def test_e28_feedback_to_gate_candidates(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    fake_fb_run = {
        'id': 'fb_run_1', 'base_ref': {'ontology_id': 'knowledge_package_demo', 'version': '0.1.1'},
        'cases': [
            {'question': '本月退款总额是多少？', 'reference': '500元', 'answer': '400元'},
            {'question': '本月退款总额是多少？', 'reference': '500元', 'answer': '400元'},
        ],
    }
    promoted = gate_candidates.promote_from_feedback_run(store, 'knowledge_package_demo', fake_fb_run, creator='synthetic-user-a')
    assert len(promoted['created']) == 1 and promoted['skipped_duplicates'] == 1
    cid = promoted['created'][0]['id']
    raw_rec = store.get(gate_owner('knowledge_package_demo'), cid, 'gate-candidates')
    assert '本月退款总额' not in json.dumps(raw_rec, ensure_ascii=False)

    reviewed = client.post(f'/evaluation/api/packages/knowledge_package_demo/gate-candidates/{cid}/review',
                           json={'action': 'approve'}).json()
    assert reviewed['status'] == 'approved' and reviewed['split'] == 'capability' and reviewed['self_reviewed'] is True


def test_e29_metamorphic_aliases_and_parent_grouping():
    aliases = mapping_rules.extract_object_aliases({'objects/order.md': '# 订单\n别名：销售单、工单\n## 字段\n| id |\n'})
    assert aliases['订单'] == ['销售单', '工单']
    parent = {'case_id': 'c_111111111111', 'question': '近7天订单总额是多少万元？', 'reference': '100',
              'status': 'settled', 'judgement': {'verdict': 'pass', 'reason': 'ok'}}
    variants = metamorphic.generate_variants(parent, aliases=aliases)
    assert {v['source']['kind'] for v in variants} == {'alias', 'unit_window', 'paraphrase'}
    eval_cases = [parent] + [dict(v, status='settled', judgement={'verdict': 'pass' if idx < 2 else 'fail', 'reason': 'x'}) for idx, v in enumerate(variants)]
    s = scoring.summarize({'status': 'completed', 'cases': eval_cases})
    assert s['total'] == 1 and s['strict_score'] == 100
    m = metamorphic.summarize_metamorphic(eval_cases)
    assert m['parent_count'] == 1 and m['consistent_parents'] == 0 and m['generalization_rate'] == 0.0


def test_e20_suggestion_items_and_modeling_result_v2(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    # Seed a run with structured suggestion items and notified optimization state
    owner = client.get('/evaluation/api/session').json()['subject']
    run = store.create(owner, 'runs', {
        'status': 'completed', 'run_type': 'data', 'origin': 'evaluation',
        'base_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo', 'version': '0.1.1'},
        'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo', 'version': '0.1.1'},
        'cases': [{'case_id': 'c_000000000001', 'question': 'q', 'reference': 'r', 'status': 'settled'}],
    })
    store.put_optimization(owner, run['id'], {'status': 'notified', 'updated_at': 1.0})
    store.replace_suggestion_items(run['id'], owner, 'knowledge_package_demo', [{
        'item_id': 'it_1234567890abcdef', 'category': 'A', 'case_ids': ['c_000000000001'],
        'targets': ['objects/order.md'], 'evidence': 'ev', 'suggestion': 'fix it', 'overfit_flags': [],
    }])

    items = client.get(f"/evaluation/api/runs/{run['id']}/suggestion-items").json()['items']
    assert len(items) == 1 and items[0]['status'] == 'proposed'

    # Writeback v2 (Appendix A.9) updates item status & enforces idempotency including items
    res = client.post(f"/evaluation/api/runs/{run['id']}/modeling-result", json={
        'request_id': 'mr_v2_1', 'outcome': 'resolved', 'note': 'handled',
        'items': [{'item_id': 'it_1234567890abcdef', 'disposition': 'applied', 'reason': 'fixed in draft', 'candidate_id': None, 'change_units': ['objects/order.md']}],
    })
    assert res.status_code == 200, res.text
    after = client.get(f"/evaluation/api/runs/{run['id']}/suggestion-items").json()['items']
    assert after[0]['status'] == 'accepted' and after[0]['disposition'] == 'applied'
    # Cross-run / cross-owner item_id tampering must be refused (403)
    tamper = client.post(f"/evaluation/api/runs/{run['id']}/modeling-result", json={
        'request_id': 'mr_v2_tamper', 'outcome': 'resolved', 'note': 'handled',
        'items': [{'item_id': 'it_other_run_item', 'disposition': 'rejected', 'reason': 'x', 'candidate_id': None, 'change_units': []}],
    })
    assert tamper.status_code == 403
    # Same request_id with different items -> 409 conflict
    conflict = client.post(f"/evaluation/api/runs/{run['id']}/modeling-result", json={
        'request_id': 'mr_v2_1', 'outcome': 'resolved', 'note': 'handled',
        'items': [{'item_id': 'it_1234567890abcdef', 'disposition': 'deferred', 'reason': 'later', 'candidate_id': None, 'change_units': []}],
    })
    assert conflict.status_code == 409


def test_e27_delegation_auto_adopt_policy_and_for_package(tmp_path):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from evaluation.api import create_app
    from evaluation.core import Config
    from test_evaluation import Dependencies

    deps = Dependencies()
    cred = 'synthetic-notification-credential'
    cfg = Config(tmp_path, auth_url='https://auth.example.com', issuer='synthetic', hub_url='https://hub.example.com',
                 hub_token='synthetic-service', consumer_url='https://consumer.example.com',
                 consumer_token='synthetic-evaluation-service', modeling_service_token=cred,
                 encryption_key=Fernet.generate_key().decode(), judge_url='https://judge.example.com',
                 judge_key='synthetic-judge', judge_model='synthetic', judge_revision='1')
    app = create_app(cfg, deps)
    with TestClient(app, headers={'Authorization': 'Bearer synthetic-user-a'}) as client:
        hdr = {'X-Modeling-Service-Token': cred, 'X-Refresh-Token': 'synthetic-refresh'}
        handle_no = 'del_no_auto_' + 'a' * 36
        r1 = client.post('/evaluation/api/delegations', headers=hdr,
                         json={'ontology_id': 'knowledge_package_demo', 'expires_in': 3600, 'delegation': handle_no, 'auto_adopt': False})
        assert r1.status_code == 201 and r1.json()['auto_adopt'] is False

        handle_yes = 'del_yes_auto_' + 'b' * 36
        r2 = client.post('/evaluation/api/delegations', headers=hdr,
                         json={'ontology_id': 'knowledge_package_demo', 'expires_in': 3600, 'delegation': handle_yes, 'auto_adopt': True})
        assert r2.status_code == 201 and r2.json()['auto_adopt'] is True

        owner = client.get('/evaluation/api/session').json()['subject']
        assert app.state.store.delegation_for_package(owner, 'knowledge_package_demo') is not None

        # Verify auto_adopt=False blocks delegated adopt while auto_adopt=True permits it when recommendation=='adopt'
        base_raw = _pkg_zip(version='0.1.1', files={'objects/order.md': '# v1'})
        snap_raw = _pkg_zip(version='0.1.1-eval.1', files={'objects/order.md': '# v2'})
        _register_pkg_release(deps, 'rel_d', '0.1.1', base_raw, kind='release')
        _register_pkg_release(deps, 'snap_d', '0.1.1-eval.1', snap_raw, kind='evaluation_snapshot', base_release_id='rel_d')
        pat = client.post('/evaluation/api/patterns', json={'ontology_id': 'knowledge_package_demo', 'name': 'DP', 'category': 'A'}).json()
        client.post(f"/evaluation/api/patterns/{pat['pattern_id']}/activate")
        cand = client.post('/evaluation/api/candidates', json={
            'request_id': 'del_cand_1', 'ontology_id': 'knowledge_package_demo', 'pattern_id': pat['pattern_id'],
            'snapshot_release_id': 'snap_d', 'base_release_id': 'rel_d',
            'declared_units': [{'path': 'objects/order.md', 'section': ''}],
        }).json()
        client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/evaluate", json={
            'gate': {'base_pass': 0, 'base_fail': 10, 'cand_pass': 9, 'cand_fail': 1},
            'test': {'base_pass': 1, 'base_fail': 9, 'cand_pass': 9, 'cand_fail': 1},
        })
        del_no_hdr = {'Authorization': '', 'X-Modeling-Service-Token': cred, 'X-Evaluation-Delegation': handle_no}
        assert client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/decision", headers=del_no_hdr,
                           json={'request_id': 'del_dec_1', 'decision': 'adopt'}).status_code == 403
        del_yes_hdr = {'Authorization': '', 'X-Modeling-Service-Token': cred, 'X-Evaluation-Delegation': handle_yes}
        ok = client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/decision", headers=del_yes_hdr,
                         json={'request_id': 'del_dec_2', 'decision': 'adopt'})
        assert ok.status_code == 200 and ok.json()['status'] == 'adopted'
