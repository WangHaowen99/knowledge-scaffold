"""Tests for deterministic code checks (E-12) and failure classification (E-10)."""
from evaluation import checks, scoring


def test_numeric_value_check_catches_0_2_percent_error_even_if_judge_passes():
    case = {'expect': {'values': [{'label': '营收', 'value': 1000, 'unit': '万元'}]}}
    res = checks.evaluate(case, '营收为 1002 万元', judge_output={'values': {'营收': 1002}})
    assert res['status'] == 'fail'
    assert checks.synthesize(res, None, 'pass') == 'fail'

    res_ok = checks.evaluate(case, '营收为 1000.5 万元', judge_output={'values': {'营收': 1000.5}})
    assert res_ok['status'] == 'pass'
    assert checks.synthesize(res_ok, None, 'pass') == 'pass'


def test_refusal_check_detects_fabrication_and_bad_refusal():
    case_refuse = {'expect': {'refusal': True}}
    fab = checks.evaluate(case_refuse, '结果是 42.5 万元', judge_output={'refused': False})
    assert fab['status'] == 'fail'
    assert fab['failure_class'] == 'fabricated'

    ok_ref = checks.evaluate(case_refuse, '当前数据不足，无法回答。', judge_output={'refused': True})
    assert ok_ref['status'] == 'pass'
    assert ok_ref['failure_class'] == 'refusal_ok'

    case_answer = {'expect': {'refusal': False}}
    bad_ref = checks.evaluate(case_answer, '无法回答该问题', judge_output={'refused': True})
    assert bad_ref['status'] == 'fail'
    assert bad_ref['failure_class'] == 'refusal_bad'


def test_refusal_check_ignores_package_versions_identifiers_and_list_markers():
    """BUG-02: Proper refusal citing package version (0.1.2), package slug, dates or numbered reasons must pass."""
    case_refuse = {
        'question': '请查询公元 2099 年合成虚拟火星分公司的年度营收明细，若知识包无此数据请说明无法回答。',
        'expect': {'refusal': True},
    }
    answer = (
        '我已完整核对知识包内容（project-alpha-1794823560，版本 0.1.2，修订 v1.0.3）。\n'
        '## 无法回答\n'
        '1. 知识包中不存在年度营收数据。\n'
        '2. 不存在公元 2099 年的数据，且 `script_v2` 为空。\n'
        '3. 截至 2026-12-23 无相关财务指标。\n'
    )
    # Works both when Judge explicitly returns refused=True and when refused is omitted.
    res_with_judge = checks.evaluate(case_refuse, answer, judge_output={'refused': True})
    assert res_with_judge['status'] == 'pass'
    assert res_with_judge['failure_class'] == 'refusal_ok'

    res_without_judge = checks.evaluate(case_refuse, answer, judge_output={})
    assert res_without_judge['status'] == 'pass'
    assert res_without_judge['failure_class'] == 'refusal_ok'

    # Hedged refusal that still fabricates a business number must still be caught as fabricated!
    hedged = '版本 0.1.2 中无法确认完整数据，但估算年度营收约为 42.5 万元。'
    fab = checks.evaluate(case_refuse, hedged, judge_output={'refused': True})
    assert fab['status'] == 'fail'
    assert fab['failure_class'] == 'fabricated'

    # Judge confirms refusal AND passes even when refusal justification cites package capability counts/days (BUG-02 residual)
    justified_refusal = (
        '无法回答该问题。经核对知识包目录，共 1 个操作、1 个对象、1 条规则，'
        '仅支持申请期限判断（普通 4 个工作日 / 加急 2 个工作日），无任何年度营收或财务指标。'
    )
    res_justified = checks.evaluate(
        case_refuse, justified_refusal, judge_output={'refused': True, 'verdict': 'pass'},
    )
    assert res_justified['status'] == 'pass'
    assert res_justified['failure_class'] == 'refusal_ok'

    # Even with judge_verdict='fail', hedged refusal is still caught as fabricated
    res_hedged_fail = checks.evaluate(
        case_refuse, hedged, judge_output={'refused': True, 'verdict': 'fail'},
    )
    assert res_hedged_fail['status'] == 'fail'
    assert res_hedged_fail['failure_class'] == 'fabricated'

    # Normal answerable case: Judge flags refused=True + fail even when answer mentions resource counts -> refusal_bad
    bad_ref_with_counts = checks.evaluate(
        {'question': '普通申请需要几天？', 'expect': {'refusal': False}},
        '知识包中有 1 个对象和 1 条规则，但我无法回答该问题。',
        judge_output={'refused': True, 'verdict': 'fail'},
    )
    assert bad_ref_with_counts['status'] == 'fail'
    assert bad_ref_with_counts['failure_class'] == 'refusal_bad'


def test_forbidden_operations_and_path_deviation():
    case_forbid = {'expect': {'forbidden_operations': ['delete_order'], 'operations': ['query_sales']}}
    res = checks.evaluate(case_forbid, 'ok', tool_names=['query_sales', 'delete_order'])
    assert res['status'] == 'fail'
    assert res['forbidden_hit'] == ['delete_order']

    case_soft = {'expect': {'operations': ['query_sales'], 'entities': ['order']}}
    soft = checks.evaluate(case_soft, 'ok', tool_names=['other_tool'])
    assert soft['status'] == 'pass'
    assert soft['path_deviation'] is True

    case_strict = {'expect': {'operations': ['query_sales'], 'strict_path': True}}
    strict = checks.evaluate(case_strict, 'ok', tool_names=['other_tool'])
    assert strict['status'] == 'fail'


def test_failure_classification_and_env_invalidation():
    assert scoring.failure_class({'status': 'execution_error', 'error': {'code': 'upstream', 'upstream_status': 429}}) == ('exec_env', False)
    assert scoring.failure_class({'status': 'execution_error', 'error': {'message': '脚本参数校验失败'}}) == ('exec_pkg', False)
    assert scoring.failure_class({'status': 'manual', 'answer_admission': {'state': 'missing_input'}, 'allow_clarification': False}) == ('clarify', False)
    assert scoring.failure_class({'status': 'manual', 'answer_admission': {'state': 'missing_input'}, 'allow_clarification': True}) == ('pass', False)

    # 6% env failure -> invalid (unavailable)
    cases = [{'status': 'completed', 'judgement': {'verdict': 'pass'}} for _ in range(94)]
    cases += [{'status': 'execution_error', 'error': {'upstream_status': 429}} for _ in range(6)]
    summary = scoring.summarize({'status': 'completed', 'cases': cases})
    assert summary['strict_score_basis'] == 'v1'
    assert summary['env_invalid'] is True
    assert summary['result_status'] == 'unavailable'
