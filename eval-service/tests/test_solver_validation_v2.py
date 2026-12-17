"""Solver validation of decision.v2 packages. Packages, events, identities and connections are all synthetic."""
import io
import json
import zipfile

from fastapi.testclient import TestClient
import pytest
import yaml

from evaluation import solver_validation
from evaluation.core import Failure, digest
from test_evaluation import wait
from test_solver_validation import (PACKAGE, _client, _front, five_nodes, graph_source, prepare, settled_case,
                                    solver_set, sse, start)

V2_KEY = 'cut_route'
V2_CARD = 'solve_cut_route_1a2b3c4d'
V2_ARGUMENTS = {'plan_month': '2026-03'}
PLAN = {'rows': [{'item': 'item_0001', 'route': 'A', 'share': 0.5}]}
OBJECTIVES = [
    {'metric': 'total_cost', 'label': '总成本', 'sense': 'min', 'value': '12.34', 'unit': '元'},
    {'metric': 'switches', 'label': '切换次数', 'sense': 'min', 'value': '2', 'unit': '次'},
]
V2_RESULT = {
    'schema_version': 'solver.authoritative-result.v2',
    'status': 'feasible',
    'authoritative': True,
    'run_id': 'run_demo',
    'job_id': 'job_v2',
    'attempt_id': 'attempt_demo',
    'knowledge_revision_id': 'revision_v2',
    'proof_level': 'solver_claimed_optimal',
    'proof_label': '最优',
    'problem_type': 'MILP',
    'objectives': OBJECTIVES,
    'gap': '0',
    'plan': PLAN,
    'constraints': [{'id': 'capacity', 'label': '能力上限', 'kind': 'hard', 'ok': True}],
    'summary': '求解完成（最优）。',
    'tables': [],
    'solver': {'engine': 'synthetic'},
    'model': {'digest': 'sha256:' + 'd' * 64, 'variables': 4, 'constraints': 3, 'integer_variables': 2},
    'snapshot': {'digest': 'sha256:' + 'e' * 64, 'read_at': '2026-01-01T00:00:00Z', 'provider': 'synthetic'},
    'reproducible': True,
    'proposal_id': None,
    'artifacts': {'plan': 'artifact://plan_v2', 'verification': 'artifact://verification_v2'},
}
DECISION = {
    'schema_version': 'decision.v2',
    'problem': {
        'type': 'MILP',
        'objectives': [
            {
                'metric': 'total_cost',
                'sense': 'min',
                'precision': '0.01',
                'rounding': 'half_even',
                'unit': '元',
                'label': '总成本',
            },
            {'metric': 'switches', 'sense': 'min', 'precision': '1', 'label': '切换次数'},
        ],
    },
    'snapshot': {
        'tables': [
            {'object': 'Batch', 'fields': ['batch_id'], 'where': {'plan_month': {'eq': '$input.plan_month'}}},
        ],
    },
    'functions': {
        'module': 'scripts/route_model.py',
        'build_model': 'build_model',
        'decode': 'decode',
        'validate': 'validate',
    },
}
# A tool output cut off by consumer's 4 KiB preview limit.
CUT_OUTPUT = '{"schema_version": "solver.authoritative-result.v2", "pl'
GOLDEN_FEASIBLE = {
    'description': '三月方案\n合成数据',
    'request': V2_ARGUMENTS,
    'snapshot': {'Batch': [{'batch_id': 'B01'}]},
    'expect': {
        'status': 'feasible',
        'objectives': {'total_cost': 12.345, 'switches': 2},
        'plan': PLAN,
        'constraints_ok': True,
    },
}
GOLDEN_INFEASIBLE = {
    'request': {'plan_month': '2026-04'},
    'snapshot': {},
    'expect': {'status': 'infeasible', 'objectives': {'total_cost': 1}},
}


def v2_package(decision_model=False, centralized=False):
    """A package whose solver operation declares decision.v2 in centralized solver/ or legacy operations/ layout."""
    execution = {'mode': 'solver_workflow'}
    front = {'resource': 'operation', 'key': V2_KEY, 'title': '路线方案', 'execution': execution}
    manifest = dict(
        id=PACKAGE,
        name='Synthetic v2 package',
        description='Synthetic data',
        kind='ontology-package',
        schema_version='0.2',
        version='0.2.0',
    )
    contract_dir = f'solver/{V2_KEY}/03-contracts-and-templates' if centralized else 'operations'
    prefix = '' if centralized else f'{V2_KEY}.'
    golden_dir = f'solver/{V2_KEY}/05-golden-tests' if centralized else f'tests/solver/{V2_KEY}'
    decision = dict(DECISION)
    if centralized:
        decision['params'] = f'solver/{V2_KEY}/02-params/params.yaml'
        base_functions = DECISION.get('functions') or {}
        decision['functions'] = {**base_functions, 'module': f'solver/{V2_KEY}/04-model-and-sim/route_model.py'}
    input_schema = {
        'type': 'object',
        'additionalProperties': False,
        'properties': {'plan_month': {'type': 'string'}},
    }
    files = {
        'index.md': '# Synthetic package',
        'objects/index.md': '# Objects',
        'operations/index.md': '# Operations',
        f'{contract_dir}/{prefix}decision.yaml': yaml.safe_dump(decision, allow_unicode=True),
        f'{contract_dir}/{prefix}input.schema.json': json.dumps(input_schema),
        f'{contract_dir}/{prefix}plan.schema.json': json.dumps({'type': 'object'}),
        f'{contract_dir}/{prefix}presentation.yaml': 'schema_version: presentation.v2\nsummary: 完成\n',
        f'{golden_dir}/t1_march.yaml': yaml.safe_dump(GOLDEN_FEASIBLE, allow_unicode=True),
        f'{golden_dir}/t2_no_plan.json': json.dumps(GOLDEN_INFEASIBLE),
        f'{golden_dir}/t3_broken.yaml': 'request: [',
        f'{golden_dir}/notes.txt': 'not a case',
    }
    if decision_model:
        execution['decision_model'] = 'route_plan'
        model_item = {
            'id': 'route_plan',
            'operation_key': V2_KEY,
            'entry': f'operations/{V2_KEY}.model.yaml',
            'input_schema': f'operations/{V2_KEY}.v1-input.schema.json',
        }
        manifest.update(solver_layout='operation-centric.v1', capabilities={'decision_models': [model_item]})
        files[f'operations/{V2_KEY}.model.yaml'] = 'id: route_plan\nprofile_id: ordered_binary_route.v1\n'
        files[f'operations/{V2_KEY}.v1-input.schema.json'] = json.dumps({'type': 'object', 'title': 'v1'})
    files['manifest.yaml'] = yaml.safe_dump(manifest, allow_unicode=True)
    files[f'operations/{V2_KEY}.md'] = _front(front) + '# 路线方案\n'
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        for name, value in files.items():
            archive.writestr(f'{PACKAGE}/{name}', value)
    return output.getvalue()


def v2_started(call='call_1', arguments=None):
    preview = V2_ARGUMENTS if arguments is None else arguments
    return {'event_type': 'tool.started', 'payload': {'name': V2_CARD, 'tool_call_id': call, 'input_preview': preview}}


def v2_authoritative(call='call_1', **changes):
    payload = {}
    for key, value in V2_RESULT.items():
        if key != 'plan':
            payload[key] = value
    return {'event_type': 'solver.result.authoritative', 'payload': {'tool_call_id': call, **payload, **changes}}


def v2_finished(output=None, call='call_1', status='completed', truncated=False):
    output = V2_RESULT if output is None else output
    preview = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    payload = {'tool_call_id': call, 'status': status, 'output_preview': preview, 'output_truncated': truncated}
    return {'event_type': 'tool.finished', 'payload': payload}


def v2_events(**changes):
    return [v2_started(), v2_authoritative(), v2_finished({**V2_RESULT, **changes})]


def v2_verdict(events, expect=None):
    case = {'solver_key': V2_KEY, 'arguments': V2_ARGUMENTS}
    calls = solver_validation.observe(sse(*events).encode())
    result = solver_validation.case_result(case, calls, {'status': 'completed'})
    first_operation = solver_validation.operations(v2_package())[0]
    specs = first_operation.get('objectives')
    return result, solver_validation.assess(result, None, expect, specs)


# ---- 包内声明与金标导入 ----


@pytest.mark.parametrize('centralized', [True, False], ids=['centralized_solver_5_layer', 'legacy_scattered'])
def test_v2_operation_is_listed_with_its_contract_and_schema(centralized):
    operation = solver_validation.operations(v2_package(centralized=centralized))[0]
    assert operation.get('solver_key') == V2_KEY
    assert operation.get('contract') == 'decision.v2'
    assert operation.get('decision_model') is None
    assert operation.get('profile_id') is None
    schema = operation.get('input_schema') or {}
    assert schema.get('properties') == {'plan_month': {'type': 'string'}}
    objectives = operation.get('objectives') or []
    assert [item.get('metric') for item in objectives] == ['total_cost', 'switches']
    assert objectives[0].get('precision') == '0.01'
    assert operation.get('golden_case_count') == 3
    dual = solver_validation.operations(v2_package(decision_model=True, centralized=centralized))[0]
    assert dual.get('contract') == 'dual'
    assert dual.get('decision_model') == 'route_plan'
    dual_schema = dual.get('input_schema') or {}
    assert dual_schema.get('title') == 'v1'
    assert not solver_validation.needs_graph_source([operation, dual])
    assert solver_validation.needs_graph_source([operation, {'solver_key': 'plan_route'}])


@pytest.mark.parametrize('centralized', [True, False], ids=['centralized_solver_5_layer', 'legacy_scattered'])
def test_golden_cases_become_validation_cases(centralized):
    value = solver_validation.golden_cases(v2_package(centralized=centralized))
    cases = {case.get('id'): case for case in value.get('cases') or []}
    assert set(cases) == {'cut_route_t1_march', 'cut_route_t2_no_plan'}
    march = cases.get('cut_route_t1_march') or {}
    assert march.get('name') == '三月方案'
    assert march.get('arguments') == V2_ARGUMENTS
    assert march.get('solver_key') == V2_KEY
    assert march.get('expect') == GOLDEN_FEASIBLE.get('expect')
    assert 'snapshot' not in march
    # An infeasible golden case keeps only its status, which is all a validation case may expect then.
    no_plan = cases.get('cut_route_t2_no_plan') or {}
    assert no_plan.get('expect') == {'status': 'infeasible'}
    assert value.get('skipped') == [{'solver_key': V2_KEY, 'name': 't3_broken.yaml', 'reason': '金标文件无法解析'}]
    # Imported cases pass the solver set definition as they are.
    defined = solver_validation.definition({'name': 'x', 'cases': value.get('cases')})
    defined_cases = defined.get('cases') or []
    assert defined_cases[0].get('expect')


@pytest.mark.parametrize('expect,message', [
    ({'status': 'unknown'}, 'feasible 或 infeasible'),
    ({'status': 'feasible', 'extra': 1}, '只能包含'),
    ({'status': 'infeasible', 'plan': {}}, '期望无可行解时'),
    ({'status': 'feasible', 'objectives': {'total_cost': 'abc'}}, '不是数值'),
    ({'status': 'feasible', 'objectives': {'total_cost': True}}, '不是数值'),
    ({'status': 'feasible', 'constraints_ok': 'yes'}, 'constraints_ok'),
    ({'status': 'feasible', 'plan': {'v': 'x' * 300000}}, 'KiB'),
])
def test_solver_set_rejects_invalid_expectations(expect, message):
    case = {'id': 'a', 'name': 'x', 'solver_key': V2_KEY, 'arguments': {}, 'expect': expect}
    with pytest.raises(Failure) as caught:
        solver_validation.definition({'name': 'x', 'cases': [case]})
    assert caught.value.code == 'case_invalid'
    assert message in caught.value.message


def test_v2_cases_plan_without_candidates_and_keep_objective_specs():
    declared = solver_validation.operations(v2_package())
    raw_case = {
        'id': 'a',
        'name': 'x',
        'solver_key': V2_KEY,
        'arguments': V2_ARGUMENTS,
        'expected_candidate_count': 4,
        'expect': GOLDEN_FEASIBLE.get('expect'),
    }
    planned = solver_validation.plan_cases([raw_case], declared)[0]
    assert planned.get('expected_candidate_count') is None
    assert planned.get('contract') == 'decision.v2'
    specs = planned.get('objective_specs') or []
    assert [spec.get('metric') for spec in specs] == ['total_cost', 'switches']


# ---- v2 取证与断言 ----


def test_v2_result_passes_every_expectation():
    result, (assertions, code, _) = v2_verdict(v2_events(), GOLDEN_FEASIBLE.get('expect'))
    assert code == ''
    assert all(item.get('passed') for item in assertions)
    expected_names = [
        'solver_tool_called',
        'arguments_match',
        'authoritative',
        'evidence',
        'objectives',
        'plan',
        'constraints_ok',
    ]
    assert [item.get('name') for item in assertions] == expected_names
    assert result.get('result_schema') == 'v2'
    assert result.get('plan_artifact_ref') == 'artifact://plan_v2'
    assert result.get('objectives') == {'total_cost': '12.34', 'switches': '2'}
    assert result.get('constraints_ok') is True
    assert not solver_validation.has_candidate_results(result)


def test_v2_result_without_expectation_checks_authority_and_evidence():
    _, (assertions, code, _) = v2_verdict(v2_events())
    assert code == ''
    assert [item.get('name') for item in assertions][-1] == 'evidence'


def test_objectives_are_rounded_like_golden_cases():
    # 12.345 at precision 0.01 with half_even is 12.34; 12.355 would be 12.36.
    half_even = {'precision': '0.01', 'rounding': 'half_even'}
    assert solver_validation.round_to_precision(12.345, half_even) == solver_validation.to_decimal('12.34')
    half_up = solver_validation.round_to_precision('12.355', {'precision': '0.01'})
    assert half_up == solver_validation.to_decimal('12.36')
    assert solver_validation.round_to_precision(7, None) == 7
    _, (_, code, reason) = v2_verdict(v2_events(), {'status': 'feasible', 'objectives': {'total_cost': '12.36'}})
    assert code == 'solver_objective_mismatch'
    assert 'total_cost' in reason
    # A metric the contract does not declare is ignored, as in the golden comparison.
    _, (_, ignored_code, _) = v2_verdict(v2_events(), {'status': 'feasible', 'objectives': {'other': 1}})
    assert ignored_code == ''


@pytest.mark.parametrize('events,expect,code', [
    (v2_events(plan={'rows': []}), {'status': 'feasible', 'plan': PLAN}, 'solver_plan_mismatch'),
    (
        [v2_started(), v2_authoritative(), v2_finished(CUT_OUTPUT, truncated=True)],
        {'status': 'feasible', 'plan': PLAN},
        'solver_plan_unverifiable',
    ),
    (
        v2_events(constraints=[{'id': 'capacity', 'kind': 'advisory', 'ok': False}]),
        {'status': 'feasible', 'constraints_ok': True},
        'solver_constraints_mismatch',
    ),
    (
        [
            v2_started(),
            v2_authoritative(artifacts={'plan': 'artifact://plan_v2'}),
            v2_finished({**V2_RESULT, 'artifacts': {'plan': 'artifact://plan_v2'}}),
        ],
        None,
        'solver_evidence_incomplete',
    ),
    ([v2_started(), v2_finished()], None, 'solver_authoritative_event_missing'),
    ([v2_started(), v2_authoritative(job_id='job_other'), v2_finished()], None, 'solver_authoritative_event_mismatch'),
    (v2_events(authoritative=False), None, 'solver_result_not_authoritative'),
    (v2_events(), {'status': 'infeasible'}, 'solver_expected_infeasible'),
    (
        [
            v2_started(),
            v2_finished(
                {'status': 'error', 'code': 'solver_golden_failed', 'phase': 'admission', 'authoritative': False},
                status='error',
            ),
        ],
        {'status': 'feasible'},
        'solver_golden_failed',
    ),
], ids=[
    'plan_differs',
    'plan_truncated',
    'constraints_differ',
    'evidence_missing',
    'event_missing',
    'event_mismatch',
    'not_authoritative',
    'expected_infeasible',
    'golden_failed',
])
def test_v2_failures_report_the_first_failed_assertion(events, expect, code):
    _, (_, found, reason) = v2_verdict(events, expect)
    assert found == code
    assert bool(reason)


def test_truncated_output_still_reads_objectives_from_the_event():
    events = [v2_started(), v2_authoritative(), v2_finished(CUT_OUTPUT, truncated=True)]
    expect = {'status': 'feasible', 'objectives': {'switches': 2}, 'constraints_ok': True}
    result, (_, code, _) = v2_verdict(events, expect)
    assert code == ''
    assert 'plan' not in result
    assert result.get('job_id') == 'job_v2'


def test_expected_infeasible_passes_on_reported_infeasibility():
    failure = {
        'status': 'error',
        'code': 'solver_reported_infeasible',
        'phase': 'solving_level_1',
        'retryable': False,
        'authoritative': False,
        'job_id': 'job_v2',
    }
    progress = {'event_type': 'solver.progress', 'payload': {'tool_call_id': 'call_1', 'status': 'running'}}
    events = [v2_started(), progress, v2_finished(failure, status='error')]
    _, (assertions, code, _) = v2_verdict(events, {'status': 'infeasible'})
    assert code == ''
    assert assertions[-1] == {'name': 'infeasible', 'passed': True}
    # Without the expectation the same outcome is a failure with the consumer's code.
    _, (_, unguarded_code, _) = v2_verdict(events)
    assert unguarded_code == 'solver_reported_infeasible'
    assert '无可行解' in solver_validation.guidance('solver_reported_infeasible')
    assert solver_validation.guidance('snapshot_timeout') == solver_validation.GUIDANCE_PREFIXES[0][1]


# ---- 端到端：v2 包的求解验证轮次 ----


@pytest.fixture(name='v2_env')
def v2_env_fixture(tmp_path):
    deps, app = _client(tmp_path)
    raw = v2_package(centralized=True)
    receipt = dict(
        release_id='release_v2',
        ontology_id=PACKAGE,
        version='0.2.0',
        kind='release',
        package_digest=digest(raw),
        status='committed',
    )
    deps.releases['release_v2'] = (raw, receipt)
    deps.events = sse(*v2_events())
    candidate_calls = []
    base_json = deps.json

    def json_call(method, base, path, **kwargs):
        if path.startswith('/api/solver/history/'):
            candidate_calls.append(path)
        return base_json(method, base, path, **kwargs)

    deps.json = json_call
    with TestClient(app) as client:
        client.headers['Authorization'] = 'Bearer synthetic-user-a'
        app.state.engine.data.graph.existing_nodes = five_nodes
        yield client, deps, candidate_calls


def test_v2_run_needs_no_graph_source_and_compares_golden_expectations(v2_env):
    client, _, candidate_calls = v2_env
    imported = client.get(f'/evaluation/api/packages/{PACKAGE}/releases/release_v2/solver-golden-cases').json()
    assert imported.get('version') == '0.2.0'
    imported_cases = imported.get('cases') or []
    assert len(imported_cases) == 2
    feasible = []
    for item in imported_cases:
        item_expect = item.get('expect') or {}
        if item_expect.get('status') == 'feasible':
            feasible.append(item)
    set_id = solver_set(client, feasible)
    response = start(client, prepare(client, '', release='release_v2', name='prepare_v2'), set_id)
    assert response.status_code == 202, response.text
    run_id = response.json().get('id')
    assert wait(client, run_id).get('status') == 'completed'
    case = settled_case(client, run_id)
    judgement = case.get('judgement') or {}
    assert judgement.get('verdict') == 'pass', judgement
    solver_info = case.get('solver') or {}
    assert solver_info.get('result_schema') == 'v2'
    assert solver_info.get('proof_level') == 'solver_claimed_optimal'
    assert 'plan' not in solver_info
    assert candidate_calls == []
    results_payload = client.get(f'/evaluation/api/runs/{run_id}/results').json()
    rows = results_payload.get('items') or []
    assert 'expect' not in rows[0]
    assert 'objective_specs' not in rows[0]


def test_v2_run_reports_objective_mismatch_with_guidance(v2_env):
    client, deps, _ = v2_env
    deps.events = sse(*v2_events(objectives=[{**OBJECTIVES[0], 'value': '20.00'}, OBJECTIVES[1]]))
    case = {
        'id': 'a',
        'name': '三月',
        'solver_key': V2_KEY,
        'arguments': V2_ARGUMENTS,
        'expect': GOLDEN_FEASIBLE.get('expect'),
    }
    set_id = solver_set(client, [case])
    preparation = prepare(client, graph_source(client), release='release_v2', name='prepare_v2_graph')
    record = start(client, preparation, set_id).json()
    run_id = record.get('id')
    assert wait(client, run_id).get('status') == 'completed'
    judgement = settled_case(client, run_id).get('judgement') or {}
    assert judgement.get('code') == 'solver_objective_mismatch'
    guidance = client.get(f'/evaluation/api/runs/{run_id}/artifacts/suggestions.md').text
    assert 'solver_objective_mismatch' in guidance
    assert '数据源' in guidance
