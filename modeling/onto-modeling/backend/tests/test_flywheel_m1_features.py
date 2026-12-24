# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Comprehensive backend tests for modeling deliverables M-01, M-02, M-03, M-04, M-05, M-10, M-12."""

from __future__ import annotations

import json
import time

import pytest

from app.services import eval_client, hub_packages, knowledge_hub, package_evaluations, publish_checks
from app.services.flywheel import background, checks, evaluation, grants, intake, optimize, publish, service, store
from app.services.onto_mcp import package_publish as mcp_publish
from app.services.publish import service as publish_service, stages as publish_stages
from app.services.workspace import WorkspaceError, _git
from tests.publish_fixtures import VALID_OBJECT_MD, VALID_OPERATION_MD
from tests.test_flywheel import (
    FEEDBACK_RUN,
    NEXT_RUN,
    OWNER,
    PACKAGE,
    RUN,
    SERVICE_TOKEN,
    SUBJECT,
    act,
    env,  # noqa: F401
    optimized,
    published,
    run_of,
    settings,
    sync,
)


# ---- M-01: 发布时真跑规则检查 ----


def test_m01_dangling_reference_blocks_web_mcp_and_flywheel_and_reports_file_alone_is_insufficient(env, monkeypatch):
    root = env['root']
    pid = env['pid']
    # 写入悬空引用，同时保留 reports/validation.md（旧实现会误认为质量检查已通过）
    (root / 'ontology/object/object_a.md').write_text(
        VALID_OBJECT_MD + '\n参考不存在的对象 [[dangling_target_demo]]。\n', encoding='utf-8'
    )
    (root / 'reports/validation.md').write_text('# Fake validation report\n', encoding='utf-8')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-qm', 'add dangling ref')

    # 1. validate 阶段不能被 reports/validation.md 蒙混过关
    readiness = publish_stages.readiness(env['manager'], pid)
    assert not readiness['ready']
    assert any(stage['key'] == 'validate' for stage in readiness['missing_stages'])

    # 2. 即使强行写入通过记录，冻结快照上的规则检查（ensure_frozen_rules）仍会以 409 ontology_check_failed 拦住
    publish_checks.save_record(
        root,
        publish_checks.current_content_revision(root),
        {'passed': True, 'errors': [], 'warnings': [], 'static_checks': {'critical': 0, 'warning': 0, 'info': 0, 'checker_version': 'v1'}},
    )
    with pytest.raises(WorkspaceError) as exc:
        hub_packages.publish(env['manager'], pid, 'm01_dangling_req', 'user-token', SUBJECT, True)
    assert exc.value.status == 409
    assert exc.value.code == publish_checks.CODE_CHECK_FAILED
    assert exc.value.details['problems']
    assert env['hub'].calls == []

    # 3. 网页发布接口 POST /releases 也被门禁链拦截（422 gate_blocked 含 rule_check）
    resp = env['client'].post(f'/api/v1/projects/{pid}/releases', json={'request_id': 'm01_web_req'})
    assert resp.status_code == 422
    assert resp.json()['code'] == 'gate_blocked'
    assert any(g['id'] == 'rule_check' for g in resp.json()['details']['gates'])

    # 4. 飞轮将 ontology_check_failed 归类为检查不通过（PUBLISH_CHECKS），MCP 视其为不可重试错误
    assert publish_checks.CODE_CHECK_FAILED in publish.PUBLISH_CHECKS
    assert mcp_publish._retryable(WorkspaceError('规则检查失败', 409, publish_checks.CODE_CHECK_FAILED)) is False

    # 5. 非管理员不能放行；管理员带理由放行可发布（方案 N7）
    denied = env['client'].post(
        f'/api/v1/projects/{pid}/releases',
        json={'request_id': 'm01_override_nonadmin', 'rule_check_override_reason': '临时放行'},
    )
    assert denied.status_code == 403 and denied.json()['code'] == 'forbidden'

    monkeypatch.setattr(
        'app.services.auth.current_user',
        lambda token, verified: {'sub': verified['sub'], 'role': 'admin', 'password_change_required': False},
    )
    allowed = env['client'].post(
        f'/api/v1/projects/{pid}/releases',
        json={'request_id': 'm01_override_admin', 'rule_check_override_reason': '存量项目首期治理放行'},
    )
    assert allowed.status_code in (200, 201), allowed.text


def test_m01_warnings_only_publish_succeeds_and_records_static_checks(env):
    root = env['root']
    pid = env['pid']
    # 操作输入表用「名称」而非「参数名称」会产生警告但无错误
    op_with_warning = VALID_OPERATION_MD.replace('| 参数名称 |', '| 名称 |')
    (root / 'ontology/operation/operation_a.md').write_text(op_with_warning, encoding='utf-8')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-qm', 'operation with warning only')
    rec = publish_checks.run_and_record(root)
    assert rec['passed'] is True
    assert rec['static_checks']['critical'] == 0
    assert rec['static_checks']['warning'] >= 1

    receipt = hub_packages.publish(env['manager'], pid, 'm01_warn_only', 'user-token', SUBJECT, True)
    assert receipt['status'] == 'committed'
    assert receipt['static_checks']['critical'] == 0
    assert receipt['static_checks']['warning'] >= 1
    assert receipt['static_checks']['checker_version'].startswith('sha256:')


# ---- M-02: 识别 F 类「智能体执行」 ----


def test_m02_parse_suggestions_skips_f_category_agent_execution_rows(env):
    mixed = '\n'.join([
        '# 评测优化建议', '',
        '| # | 用例 | 归因 | 依据 | 建议修订 | 落点 | item_id |',
        '|---|---|---|---|---|---|---|',
        '| 1 | 1 | F 智能体执行 | 消费侧检索策略待改进 | 调整消费侧检索 | consumer | it_f1 |',
        '| 2 | 2 | A 知识缺失 | 缺少业务口径 | 补齐指标口径 | ontology/metric/m.md | it_a1 |',
        '| 3 | 3 | F 智能体执行 | 工具调用顺序问题 | 调整提示词 | consumer | it_f2 |',
        '',
    ])
    assert intake.parse_suggestions(mixed) == {'count': 1, 'categories': ['知识缺失']}

    only_f = '\n'.join([
        '# 评测优化建议', '',
        '| # | 用例 | 归因 | 依据 | 建议修订 | 落点 | item_id |',
        '|---|---|---|---|---|---|---|',
        '| 1 | 1 | F 智能体执行 | 消费侧推理异常 | 仅消费侧改进 | consumer | it_f1 |',
        '',
    ])
    assert intake.parse_suggestions(only_f) == {'count': 0, 'categories': []}

    # 当评测建议里全部为 F 类时，飞轮直接标记 ignored (nothing_to_optimize)，不修改知识包
    orig_files = env['evaluation'].files

    def _only_f_files(rid):
        return {**orig_files(rid), 'suggestions.md': only_f.encode('utf-8')}

    env['evaluation'].files = _only_f_files
    env['evaluation'].complete(RUN)
    view = sync(env)
    run = run_of(view, 'FW-001')
    assert run['status'] == 'ignored' and run['reason'] == 'nothing_to_optimize'


# ---- M-03: 读取给建模的专用产物 + 整套 404 回退 ----


def test_m03_fetch_import_prefers_modeling_artifacts_and_falls_back_whole_set(tmp_path, monkeypatch):
    requested = []

    hdrs = {'x-artifact-revision': '1', 'x-artifact-stem': 'eval-20261031-101010-abc123'}

    def fake_request(method, path, token, **kwargs):
        requested.append(path)
        if path.endswith('/artifacts/report.modeling.md'):
            return b'# Modeling Report\n', hdrs
        if path.endswith('/artifacts/answers.modeling.json'):
            return b'{"answers": []}', hdrs
        if path.endswith('/artifacts/context.json'):
            return b'{"ctx": 1}', hdrs
        if path.endswith('/artifacts/suggestions.modeling.md'):
            return b'# Modeling Suggestions\n', hdrs
        raise WorkspaceError('not found', 404, 'eval_not_found')

    monkeypatch.setattr(eval_client, 'request', fake_request)
    art = package_evaluations.Artifacts(
        revision=1, status='ready', stem='eval-20261031-101010-abc123', generated_at=1000.0,
        report='ready', suggestions='ready',
    )
    rev, stem, files, ctx = package_evaluations._fetch_import(RUN, art, 'token-a')
    assert rev == 1 and stem == 'eval-20261031-101010-abc123' and ctx == {'ctx': 1}
    assert files['report.md'] == b'# Modeling Report\n'
    assert files['answers.json'] == b'{"answers": []}'
    assert files['suggestions.md'] == b'# Modeling Suggestions\n'
    assert any('report.modeling.md' in p for p in requested)
    assert any('suggestions.modeling.md' in p for p in requested)

    # 任意专用产物返回 404 时，整套回退到旧文件名（不混读新旧）
    requested.clear()

    def fallback_request(method, path, token, **kwargs):
        requested.append(path)
        if '.modeling.' in path:
            raise WorkspaceError('not found', 404, 'eval_not_found')
        if path.endswith('/artifacts/report.md'):
            return b'# Legacy Report\n', hdrs
        if path.endswith('/artifacts/answers.json'):
            return b'{"legacy": true}', hdrs
        if path.endswith('/artifacts/context.json'):
            return b'{"ctx": 1}', hdrs
        if path.endswith('/artifacts/suggestions.md'):
            return b'# Legacy Suggestions\n', hdrs
        raise WorkspaceError('unexpected', 500)

    monkeypatch.setattr(eval_client, 'request', fallback_request)
    rev2, stem2, files2, _ = package_evaluations._fetch_import(RUN, art, 'token-a')
    assert rev2 == 1 and stem2 == 'eval-20261031-101010-abc123'
    assert files2['report.md'] == b'# Legacy Report\n'
    assert files2['answers.json'] == b'{"legacy": true}'
    assert files2['suggestions.md'] == b'# Legacy Suggestions\n'


# ---- M-04: 主分 strict_score 展示与命名 ----


def test_m04_strict_score_and_categories_carried_through_intake_and_finish(env):
    env['evaluation'].complete(RUN)
    # 注入 E-05 新增字段 strict_score / strict_score_basis / categories
    env['evaluation'].listing['releases'][0]['summary'].update(
        strict_score=78, strict_score_basis='pass_only_v2', categories={'A': 2, 'C': 1}
    )
    view = sync(env)
    run = run_of(view, 'FW-001')
    assert run['strict_score'] == 78
    assert run['score'] == 78
    assert run['strict_score_basis'] == 'pass_only_v2'
    assert run['categories'] == {'A': 2, 'C': 1}

    # 优化并发布后，下一轮带 strict_score 到达时历史记录展示「主分 …（通过题数 x / y）」
    optimized(env)
    published(env, 'FW-001')
    env['evaluation'].complete(
        NEXT_RUN, release='release_2', version='0.1.2', finished=3000.0,
        cases={'total': 4, 'pass': 3, 'partial': 1, 'fail': 0, 'error': 0, 'manual': 0, 'valid': 4,
               'score': 88, 'strict_score': 85, 'result_status': 'complete'},
    )
    view = sync(env)
    fw1 = run_of(view, 'FW-001')
    assert fw1['after_strict_score'] == 85
    assert fw1['after_cases'] == {'total': 4, 'pass': 3}
    detail = env['client'].get(f"/api/v1/projects/{env['pid']}/flywheel/runs/FW-001").json()
    assert any('主分 85%（通过题数 3 / 4）' in item['text'] for item in detail['history'])


# ---- M-05: 过渡项对比评测 + 退化停止 + 不确定转人工 + 404 回退 rerun ----


def test_m05_comparison_gate_regression_inconclusive_and_404_fallback(env, monkeypatch):
    # 1. 评测服务支持 POST /comparisons：发起对比评测而非 rerun
    compare_calls = []

    def fake_compare(credential, run_id, baseline, candidate, request_id, **kwargs):
        compare_calls.append((run_id, baseline, candidate, kwargs.get('purpose')))
        return {'id': 'cmp_demo_001', 'status': 'running', 'runs': {'baseline': run_id, 'candidate': NEXT_RUN}}

    monkeypatch.setattr(eval_client, 'compare', fake_compare)
    env['evaluation'].complete(RUN)
    sync(env)
    optimized(env)
    published(env, 'FW-001')
    assert act(env, 'FW-001', 'evaluate').status_code == 200
    assert len(compare_calls) == 1
    assert compare_calls[0][3] == 'gate'
    st = store.load(env['pid'], SUBJECT)
    assert store.find(st, 'FW-001')['evaluation']['kind'] == 'comparison'
    assert store.find(st, 'FW-001')['evaluation']['comparison_id'] == 'cmp_demo_001'

    # 2. 对比评测返回强退化（stage=p0, regressed_strong=1）：直接停止循环为 blocked(regressed)，不增 auto_rounds
    settings(env, optimize=True)
    before_rounds = store.load(env['pid'], SUBJECT)['auto_rounds']
    entry = env['evaluation'].complete(NEXT_RUN, release='release_2', version='0.1.2', finished=3000.0)
    entry['comparison'] = {'stage': 'p0', 'verdict': 'regressed', 'regressed_strong': 1, 'improved_strong': 0}
    env['evaluation'].listing['releases'][-1]['comparison'] = entry['comparison']
    view = sync(env)
    fw1 = run_of(view, 'FW-001')
    fw2 = run_of(view, 'FW-002')
    assert fw1['status'] == 'blocked' and fw1['reason'] == 'regressed'
    assert fw2['status'] == 'blocked' and fw2['reason'] == 'regressed'
    assert store.load(env['pid'], SUBJECT)['auto_rounds'] == before_rounds

    # 3. 对比评测返回 inconclusive：停在 waiting_optimize 且 human_hold=True, reason='comparison_inconclusive'
    state_obj = store.empty()
    state_obj['settings']['optimize'] = True
    state_obj['baseline'] = True
    inconclusive_entry = {
        'run_id': '1' * 32, 'release_id': 'release_2', 'version': '0.1.2',
        'summary': {'total': 4, 'pass': 2, 'partial': 1, 'fail': 1, 'error': 0, 'manual': 0, 'score': 62},
        'artifacts': {'revision': 1, 'status': 'ready', 'report': 'ready', 'suggestions': 'ready'},
        'comparison': {'stage': 'p1', 'verdict': 'inconclusive', 'regressed_strong': 0},
    }
    created = intake.take_in(state_obj, [inconclusive_entry], 'release_2', {'1' * 32: {'count': 2, 'categories': ['规则']}})
    assert created[0]['status'] == 'waiting_optimize'
    assert created[0]['human_hold'] is True
    assert created[0]['reason'] == 'comparison_inconclusive'

    # 4. 评测服务不支持 /comparisons（404 eval_not_found）时自动回退到 rerun
    def compare_404(*args, **kwargs):
        raise WorkspaceError('not found', 404, 'eval_not_found')

    monkeypatch.setattr(eval_client, 'compare', compare_404)
    st = store.load(env['pid'], SUBJECT)
    with store.update(env['pid'], SUBJECT) as cur:
        r = store.find(cur, 'FW-001')
        r['status'] = 'waiting_evaluation'
        r['reason'] = ''
    assert act(env, 'FW-001', 'evaluate').status_code == 200
    assert len(env['evaluation'].reruns) == 1
    assert store.find(store.load(env['pid'], SUBJECT), 'FW-001')['evaluation']['kind'] == 'rerun'


# ---- M-10: 回写逐条处置 ----


def test_m10_dispositions_written_back_on_publish_resolved_and_failure(env):
    root = env['root']
    pid = env['pid']
    dispositions = [
        {'item_id': 'it_001', 'disposition': 'applied', 'reason': '已补齐口径规则', 'change_units': ['objects/object_a.md']},
        {'item_id': 'it_002', 'disposition': 'rejected', 'reason': '与业务规范冲突'},
    ]
    # 1. 助手写出 .ontology-state/flywheel-dispositions.json，优化后发布回写携带 items
    env['evaluation'].complete(RUN)
    sync(env)
    assert act(env, 'FW-001', 'optimize').status_code == 200
    (root / 'ontology/object/object_a.md').write_text(VALID_OBJECT_MD + '\n- 补充说明\n', encoding='utf-8')
    disp_path = root / '.ontology-state' / 'flywheel-dispositions.json'
    disp_path.parent.mkdir(parents=True, exist_ok=True)
    disp_path.write_text(json.dumps(dispositions, ensure_ascii=False), encoding='utf-8')
    env['assistant'].finish()
    sync(env, reconcile=False)
    published(env, 'FW-001')
    sync(env, reconcile=True)

    assert env['evaluation'].writebacks
    last_wb = env['evaluation'].writebacks[-1]
    assert 'items' in last_wb
    assert [it['item_id'] for it in last_wb['items']] == ['it_001', 'it_002']
    assert last_wb['items'][0]['change_units'] == ['objects/object_a.md']

    # 2. POST /evaluations/{run_id}/failure 接受 items 并传给评测服务
    resp = env['client'].post(
        f'/api/v1/projects/{pid}/evaluations/{RUN}/failure',
        json={'note': '建议无法落实', 'items': [{'item_id': 'it_003', 'disposition': 'deferred', 'reason': '待补充资料'}]},
    )
    assert resp.status_code == 200, resp.text
    fail_wb = env['evaluation'].writebacks[-1]
    assert fail_wb['outcome'] == 'failed'
    assert fail_wb['items'][0]['item_id'] == 'it_003'
    assert fail_wb['items'][0]['disposition'] == 'deferred'


# ---- M-12: 委托范围与 auto_adopt 授权 ----


def test_m12_auto_adopt_delegation_registers_and_revokes_on_untick(env, monkeypatch):
    registered_bodies = []
    orig_delegate = eval_client.delegate

    def spy_delegate(token, ontology_id, ttl, handle, refresh='', *, auto_adopt=False):
        registered_bodies.append({'handle': handle, 'auto_adopt': auto_adopt, 'refresh': bool(refresh)})
        return {
            'delegation': handle,
            'expires_at': int(time.time()) + ttl,
            'login': bool(refresh),
            'auto_adopt': auto_adopt,
        }

    monkeypatch.setattr(eval_client, 'delegate', spy_delegate)

    # 1. 打开 publish + 勾选 auto_adopt → 委托登记带 auto_adopt=True
    view = settings(env, publish=True, auto_adopt=True)
    assert view['settings']['auto_adopt'] is True
    assert view['delegation']['auto_adopt'] is True
    assert registered_bodies[-1]['auto_adopt'] is True
    first_handle = registered_bodies[-1]['handle']

    # 2. 取消勾选 auto_adopt → 撤销旧委托并重新登记 auto_adopt=False
    view2 = settings(env, auto_adopt=False)
    assert view2['settings']['auto_adopt'] is False
    assert view2['delegation']['auto_adopt'] is False
    assert registered_bodies[-1]['auto_adopt'] is False
    assert first_handle in env['evaluation'].revoked
    assert any('已撤销后台委托的自动采纳授权' in a['description'] for a in view2['audit'])
