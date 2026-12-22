"""Synthetic query receipts: equal answers cannot replace required execution evidence."""
import json

import pytest

from evaluation import execution_evidence as evidence
from evaluation import artifacts, carryover, suggestions
from evaluation.core import Failure
from test_evaluation import environment, preparation
from test_run_artifacts import settled, start, until


def replay(name='business_data_search', status='completed', count=1):
    events = []
    def emit(kind, payload):
        events.append({'seq': len(events) + 1, 'event_type': kind, 'payload': payload})
    emit('run.started', {})
    for number in range(count):
        key = f'synthetic-call-{number}'
        emit('tool.started', {'name': name, 'tool_call_id': key,
                             'input_preview': {'entity': 'synthetic_item', 'action': 'query'}})
        emit('tool.finished', {'name': name, 'tool_call_id': key, 'status': status,
                              'output_preview': json.dumps({'records': [{'count': 2}],
                                  'evidence': [{'query_digest': 'synthetic-query-digest'}]})})
    emit('turn.finished', {'status': 'completed'})
    return events


def stream(events):
    return ''.join('data: ' + json.dumps(event) + '\n\n' for event in events)


def gate(events):
    collected = evidence.collect(events)
    return evidence.check(evidence.requirement('请查询配套业务数据，统计合成记录数量。'), collected)


@pytest.mark.parametrize('question,mode', [
    ('请查询配套业务数据，统计合成记录数量。', 'business_query'),
    ('请查询\n业务数据，统计合成记录数量。', 'business_query'),
    ('Query the database for synthetic records.', 'business_query'),
    ('独立假设场景，无需查询业务数据，计算 1+1。', 'reasoning_only'),
    ('仅依据题干，计算 1+1。', 'reasoning_only'),
    ('独立假设场景。但请查询业务数据。', 'ambiguous'),
])
def test_requirements(question, mode):
    assert evidence.requirement(question)['mode'] == mode
    assert evidence.requirement(question, 'business_query')['source'] == 'explicit'


@pytest.mark.parametrize('damage', ['absent', 'gap', 'no_terminal', 'unclosed', 'truncated', 'no_anchor', 'overflow',
                                    'input_redacted', 'output_redacted'])
def test_incomplete_receipts_cannot_pass(damage):
    events = replay(count=21 if damage == 'overflow' else 1)
    if damage == 'absent': events = []
    if damage == 'gap': events[1]['seq'] = 99
    if damage == 'no_terminal': events.pop()
    if damage == 'unclosed': events.pop(2)
    if damage == 'truncated': events[2]['payload']['output_truncated'] = True
    if damage == 'input_redacted': events[1]['payload']['omitted'] = {'sensitive_fields_redacted': 1}
    if damage == 'output_redacted': events[2]['payload']['omitted'] = {'sensitive_fields_redacted': 1}
    if damage == 'no_anchor': events[2]['payload']['output_preview'] = '{"evidence":"I queried"}'
    assert gate(events)['status'] == 'unverifiable'


def test_no_query_ontology_only_failure_and_success():
    assert gate(replay(count=0))['status'] == 'missing_query'
    assert gate(replay(name='ontology_context'))['status'] == 'missing_query'
    assert gate(replay(status='failed'))['status'] == 'query_failed'
    assert gate(replay())['status'] == 'review'
    assert gate(replay(count=13))['status'] == 'review'  # Beyond old suggestion preview limit.
    events = replay(name='execute_script')
    assert gate(events)['status'] == 'missing_query'
    events[2]['payload']['business_query_audit'] = {'status': 'completed', 'plan_digest': 'synthetic-plan', 'action': 'query'}
    assert gate(events)['status'] == 'review'


def test_intercepted_lookup_is_neither_query_evidence_nor_a_query_failure():
    events = replay(count=2)
    events[1]['payload']['input_preview']['action'] = 'lookup_values'
    events[2]['payload'].update(status='skipped', output_preview=json.dumps({
        'status': 'skipped', 'error_code': 'VALUE_BINDING_UNSUPPORTED',
    }))
    collected = evidence.collect(events)
    assert collected['trace_complete']
    assert collected['query_failures'] == 0
    assert [receipt['action'] for receipt in collected['receipts']] == ['query']
    assert gate(events)['status'] == 'review'

    events[3:] = [dict(events[-1], seq=4)]
    assert gate(events)['status'] == 'missing_query'


def test_judge_preview_keeps_query_records_when_diagnostics_exceed_its_budget():
    events = replay()
    finished = events[2]['payload']
    output = json.loads(finished['output_preview'])
    output['action_contract'] = {'response_audit': 'x' * evidence.PREVIEW_CHARS}
    finished['output_preview'] = json.dumps(output)
    receipt = evidence.collect(events)['receipts'][0]
    assert json.loads(receipt['output'])['records'] == [{'count': 2}]
    assert gate(events)['status'] == 'review'

    output['truncated'] = True
    finished['output_preview'] = json.dumps(output)
    assert gate(events)['status'] == 'unverifiable'


@pytest.mark.parametrize('field,truncated', [
    ('business_query_audit', False), ('output_projection', False), ('output_preview', True),
])
def test_only_redaction_of_judge_evidence_invalidates_new_receipts(field, truncated):
    events = replay()
    events[2]['payload']['omitted'] = {'sensitive_fields_redacted': 1, 'affected_fields': [field]}
    assert evidence.collect(events, precise=True)['receipts'][0]['truncated'] is truncated
    assert evidence.collect(events)['receipts'][0]['truncated']


def test_unrelated_routing_denial_does_not_turn_a_wrong_answer_into_manual_review():
    events = replay(status='failed')
    events[2]['payload']['presentation'] = {'kind': 'query_skipped', 'code': 'ACTION_TASK_MISMATCH'}
    collected = evidence.collect(events, precise=True)
    requirement = evidence.requirement('合成查询', 'business_query')
    verification = evidence.check(requirement, collected, distinguish_routing=True)
    blocked = {'status': 'routing_blocked', 'reason': 'Synthetic required read', 'receipt_ids': ['synthetic-call-0']}
    assert evidence.blocked_query(collected, blocked)['status'] == 'query_failed'
    assert evidence.blocked_query(collected, {**blocked, 'receipt_ids': ['missing']}) is None
    wrong = {'verdict': 'fail', 'reason': 'Synthetic wrong answer', 'source': 'judge'}
    result, _, status = evidence.finalize(wrong, verification, collected, revised=True)
    assert status == 'settled'
    assert result == wrong


def test_routing_denial_does_not_make_a_truncated_success_scorable():
    events = replay(count=2)
    events[2]['payload'].update(status='failed', presentation={
        'kind': 'query_skipped', 'code': 'ACTION_TASK_MISMATCH',
    })
    events[4]['payload']['output_truncated'] = True
    collected = evidence.collect(events, precise=True)
    requirement = evidence.requirement('合成查询', 'business_query')
    assert evidence.check(requirement, collected, distinguish_routing=True)['status'] == 'unverifiable'


def test_script_derivation_cannot_replace_query_receipts():
    events = replay(name='execute_script')
    events[1]['payload']['input_preview'] = {'operation_key': 'calculate', 'arguments': {'amount': 2}}
    events[2]['payload']['output_preview'] = {'total': 4}
    collected = evidence.collect(events, precise=True)
    assert json.loads(collected['derivations'][0]['output']) == {'total': 4}
    assert collected['query_successes'] == 0
    requirement = evidence.requirement('合成查询', 'business_query')
    assert evidence.check(requirement, collected, distinguish_routing=True)['status'] == 'missing_query'
    events[2]['payload']['output_truncated'] = True
    assert 'derivations' not in evidence.collect(events, precise=True)


def test_script_evidence_is_rechecked_independently_before_pass(environment):
    client, _, deps, _ = environment
    events = replay()
    events[3:3] = replay(name='execute_script')[1:3]
    events[3]['payload']['tool_call_id'] = 'synthetic-script'
    events[3]['payload']['input_preview'] = {'operation_key': 'calculate', 'arguments': {'factor': 2}}
    events[4]['payload']['tool_call_id'] = 'synthetic-script'
    events[4]['payload']['output_preview'] = {'total': 2}
    for seq, event in enumerate(events, 1):
        event['seq'] = seq
    deps.events = stream(events)
    original = deps.json
    reviews = []

    def score(method, base, path, **kwargs):
        if path != '/chat/completions':
            return original(method, base, path, **kwargs)
        user = json.loads(kwargs['json']['messages'][1]['content'])
        if 'execution_evidence' not in user:
            return original(method, base, path, **kwargs)
        reviews.append(user)
        assessment = {'status': 'supported', 'reason': 'Matching value', 'receipt_ids': ['synthetic-call-0']}
        if 'ground_truth' in user:
            result = {'verdict': 'pass', 'reason': 'Matching value', 'execution': assessment}
        else:
            assert user['execution_evidence']['derivations']
            result = {'execution': {**assessment, 'status': 'unsupported', 'reason': 'Factor missing from the receipt'}}
        return {'choices': [{'message': {'tool_calls': [{'function': {
            'name': 'submit_verdict', 'arguments': json.dumps(result),
        }}]}}]}

    deps.json = score
    run = start(client, preparation(client), [('请查询业务数据并按倍率计算结果。', '2')], 'synthetic_script_gate')
    settled(client, run['id'])
    case = client.get(f"/evaluation/api/runs/{run['id']}/results/0/answer").json()
    assert len(reviews) == 2
    assert case['answer_judgement']['verdict'] == 'pass'
    assert case['judgement']['verdict'] == 'fail'
    assert case['execution_verification']['status'] == 'unsupported'


@pytest.mark.parametrize('assessment,expected', [
    ({'status': 'supported', 'reason': 'Synthetic record count matches', 'receipt_ids': ['synthetic-call-0']}, 'verified'),
    ({'status': 'supported', 'reason': 'Synthetic claim', 'receipt_ids': ['forged']}, 'unverifiable'),
    ({'status': 'supported', 'reason': 'Synthetic claim', 'receipt_ids': []}, 'unverifiable'),
    ({'status': 'unsupported', 'reason': 'Synthetic unrelated query', 'receipt_ids': []}, 'unsupported'),
    ({}, 'unverifiable'),
])
def test_judge_must_cite_actual_receipts(assessment, expected):
    collected = evidence.collect(replay())
    answer = {'verdict': 'pass', 'reason': 'Synthetic matching answer'}
    result, verification, status = evidence.finalize(answer, gate(replay()), collected, assessment)
    assert verification['status'] == expected
    assert (result or {}).get('verdict') == ('pass' if expected == 'verified' else 'fail' if expected == 'unsupported' else None)


@pytest.mark.parametrize('scenario,expected', [('missing', 'missing_query'), ('success', 'verified'),
    ('unrelated', 'unsupported'), ('failure', 'query_failed'), ('absent', 'unverifiable'), ('rule', 'not_required'),
    ('output_redacted', 'unverifiable'), ('multiline_missing', 'missing_query'),
    ('long_complete_receipt', 'verified'), ('long_truncated_receipt', 'unverifiable'),
    ('other_receipt_suffices', 'verified'), ('needed_receipt_truncated', 'unverifiable'),
    ('cited_truncated_receipt', 'judge_error'), ('recovered_routing', 'verified'), ('recheck', 'verified'),
    ('recheck_missing_input', 'unverifiable')])
def test_real_engine_query_gate_and_diagnostic_artifacts(environment, scenario, expected):
    client, app, deps, _ = environment
    mixed_receipts = scenario in ('other_receipt_suffices', 'needed_receipt_truncated', 'cited_truncated_receipt')
    recovered_routing = scenario == 'recovered_routing'
    count = 0 if scenario in ('missing', 'multiline_missing') else 2 if mixed_receipts or recovered_routing else 1
    events = replay(count=count,
                    status='failed' if scenario == 'failure' else 'completed')
    if scenario == 'output_redacted':
        events[2]['payload']['omitted'] = {'sensitive_fields_redacted': 1}
    if scenario in ('long_complete_receipt', 'long_truncated_receipt'):
        payload = events[2]['payload']
        output = json.loads(payload['output_preview'])
        output['records'] = [{'description': 'x' * 2100}, {'count': 2}]
        payload['output_preview'] = json.dumps(output)
        payload['output_truncated'] = scenario == 'long_truncated_receipt'
    if mixed_receipts:
        payload = events[4]['payload']
        output = json.loads(payload['output_preview'])
        output['records'] = [{'description': 'x' * 4200}]
        payload['output_preview'] = json.dumps(output)[:4096]
        payload['output_truncated'] = True
        payload['business_query_audit'] = {'status': 'completed', 'plan_digest': 'synthetic-plan'}
    if recovered_routing:
        events[2]['payload'].update(
            status='failed', presentation={'kind': 'query_skipped', 'code': 'ACTION_TASK_MISMATCH'},
            output_preview=json.dumps({'reason': 'Synthetic routing opinion: only a stored value is acceptable.'}),
        )
    deps.events = '' if scenario == 'absent' else stream(events)
    original = deps.json
    received = []
    def score(method, base, path, **kwargs):
        if path == '/chat/completions':
            payload = json.loads(kwargs['json']['messages'][1]['content'])
            if 'execution_evidence' in payload:
                received.append(payload)
                execution_status = {'unrelated': 'unsupported',
                                    'needed_receipt_truncated': 'unverifiable',
                                    'recheck_missing_input': 'unverifiable'}.get(scenario, 'supported')
                receipt = 'synthetic-call-1' if scenario == 'cited_truncated_receipt' or recovered_routing else 'synthetic-call-0'
                value = {'verdict': 'pass', 'reason': 'Synthetic matching answer',
                         'answer_admission': {'status': 'answer', 'reason': 'Synthetic answer'}, 'execution': {
                    'status': execution_status, 'reason': 'Synthetic relevance check', 'receipt_ids': [receipt]}}
                if scenario == 'recheck' and len(received) == 1:
                    value.pop('execution')
                if len(received) == 2:
                    assert 'ground_truth' not in payload
                    assert payload['execution_evidence'] == received[0]['execution_evidence']
                    schema = kwargs['json']['tools'][0]['function']['parameters']
                    assert schema['required'] == ['execution']
                    value = {'execution': value['execution']}
                return {'choices': [{'message': {'tool_calls': [{'function': {'name': 'submit_verdict', 'arguments': json.dumps(value)}}]}}]}
        return original(method, base, path, **kwargs)
    deps.json = score
    question = '纯规则：1+1？' if scenario == 'rule' else '请查询业务数据，统计合成记录数量。'
    if scenario == 'multiline_missing':
        question = '请查询\n业务数据，统计合成记录数量。'
    run = start(client, preparation(client), [(question, '2')], 'synthetic_evidence_run')
    rid = run['id']
    done = settled(client, rid)
    case = client.get(f'/evaluation/api/runs/{rid}/results/0/answer').json()
    if scenario in ('cited_truncated_receipt', 'recheck', 'recheck_missing_input'):
        assert len(received) == 2
    if expected == 'judge_error':
        assert case['status'] == 'judge_error' and case['error']['code'] == 'judge_protocol'
        assert case['answer_judgement']['verdict'] == 'pass'
        assert not case.get('judgement')
        return
    assert case['execution_verification']['status'] == expected
    assert case['answer_judgement']['verdict'] == 'pass'
    assert case['question'] == question and case['reference'] == '2'
    if expected in ('verified', 'not_required'):
        assert case['judgement']['verdict'] == 'pass'
    else:
        assert (case.get('judgement') or {}).get('verdict') != 'pass'
        assert done['delivery']['state'] == 'diagnose'
        text = client.get(f'/evaluation/api/runs/{rid}/artifacts/suggestions.md').text
        assert '不据此生成知识包修订建议' in text
        assert suggestions.failed_cases({'cases': [case]}) == []
    stored = client.get(f'/evaluation/api/runs/{rid}/results/0/evidence').json()
    assert stored['execution']['trace_complete'] == (scenario != 'absent')
    assert bool(received) == (mixed_receipts or recovered_routing or scenario in (
        'success', 'unrelated', 'long_complete_receipt', 'recheck', 'recheck_missing_input'))
    if recovered_routing:
        denied, success = received[0]['execution_evidence']['receipts']
        assert denied['routing_denied'] and denied['input'] and denied['id']
        assert 'output' not in denied
        assert json.loads(success['output'])['records'] == [{'count': 2}]
        assert 'only a stored value is acceptable' in stored['execution']['receipts'][0]['output']
    if mixed_receipts:
        scoring_evidence = received[0]['execution_evidence']
        assert scoring_evidence['truncated_receipt_count'] == 1
        assert [receipt['id'] for receipt in scoring_evidence['receipts']] == ['synthetic-call-0']
        assert stored['execution']['receipts'][1]['truncated'] is True
    if scenario == 'long_complete_receipt':
        receipt = received[0]['execution_evidence']['receipts'][0]
        assert json.loads(receipt['output'])['records'][-1] == {'count': 2}
    if expected == 'unverifiable':
        assert done['summary']['execution_unverified'] == 1
        report = client.get(f'/evaluation/api/runs/{rid}/artifacts/report.md').text
        assert '无法核实' in report


@pytest.mark.parametrize('kind,complete_receipts,fenced', [
    ('invalid_response_json', False, False),
    ('invalid_json', False, True),
    ('tool_call_missing', False, False),
    ('field_invalid', True, True),
    ('trailing_comma', False, False),
    ('trailing_comma', True, False),
    ('bom_and_trailing_commas', True, False),
    ('fenced_arguments', True, True),
    ('decoded_arguments', True, False),
    ('encoded_arguments', True, False),
    ('content_only', True, False),
    ('content_with_empty_tool_calls', False, False),
    ('content_with_explanation', True, False),
    ('ambiguous_tool_calls', True, False),
    ('missing_execution_then_invalid_review', False, True),
])
def test_judge_recovers_format_errors_with_same_answer_and_evidence(
        environment, kind, complete_receipts, fenced):
    client, _, deps, _ = environment
    events = replay(count=2)
    output = json.loads(events[2]['payload']['output_preview'])
    output['truncated'] = not complete_receipts
    events[2]['payload']['output_preview'] = json.dumps(output)
    deps.events = stream(events)
    original = deps.json
    calls = []

    def score(method, base, path, **kwargs):
        request = kwargs.get('json') or {}
        if path != '/chat/completions' or 'execution_evidence' not in request['messages'][1]['content']:
            return original(method, base, path, **kwargs)
        calls.append(request)
        result = {'verdict': 'pass', 'reason': 'Synthetic matching answer', 'execution': {
            'status': 'supported' if complete_receipts else 'unverifiable',
            'reason': 'Two complete query results' if complete_receipts else 'Missing the first query result',
            'receipt_ids': ['synthetic-call-0', 'synthetic-call-1'] if complete_receipts else []}}
        arguments = json.dumps(result)
        if kind == 'missing_execution_then_invalid_review':
            if len(calls) == 1:
                arguments = json.dumps({k: v for k, v in result.items() if k != 'execution'})
            elif len(calls) == 2:
                arguments = '{"execution":'
            else:
                content = '```json\n' + json.dumps({'execution': result['execution']}) + '\n```'
                return {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}
        elif len(calls) == 1:
            if kind == 'invalid_response_json':
                raise Failure('invalid_response', '依赖响应格式错误', 502, 'dependency')
            if kind == 'tool_call_missing':
                return {'choices': [{'message': {'content': 'Synthetic plain text'}}]}
            if kind == 'trailing_comma':
                arguments = arguments[:-1] + ', }'
            elif kind == 'bom_and_trailing_commas':
                arguments = '\ufeff' + arguments[:-2] + ', }, }'
            elif kind == 'fenced_arguments':
                arguments = '```JSON\r\n' + arguments + '\r\n```'
            elif kind == 'decoded_arguments':
                arguments = result
            elif kind == 'encoded_arguments':
                arguments = json.dumps(arguments)
            elif kind in ('content_only', 'content_with_empty_tool_calls', 'content_with_explanation'):
                message = {'content': arguments}
                if kind == 'content_with_empty_tool_calls':
                    message['tool_calls'] = []
                elif kind == 'content_with_explanation':
                    message['content'] = 'Synthetic explanation\n' + arguments
                return {'choices': [{'message': message}]}
            elif kind == 'ambiguous_tool_calls':
                tool_calls = [{'function': {'name': 'submit_verdict',
                                            'arguments': json.dumps({**result, 'verdict': verdict})}}
                              for verdict in ('fail', 'pass')]
                return {'choices': [{'message': {'tool_calls': tool_calls, 'content': arguments}}]}
            elif kind == 'invalid_json':
                arguments = arguments[:-1]
            else:
                arguments = json.dumps({**result, 'verdict': None})
        else:
            content = '```json\n' + arguments + '\n```' if fenced else arguments
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}
        return {'choices': [{'message': {'tool_calls': [{
            'function': {'name': 'submit_verdict', 'arguments': arguments}}]}}]}

    deps.json = score
    run = start(client, preparation(client), [('请查询业务数据，核对合成记录。', '2')], 'synthetic_judge_recovery')
    settled(client, run['id'])
    case = client.get(f"/evaluation/api/runs/{run['id']}/results/0/answer").json()
    assert case['status'] == ('settled' if complete_receipts else 'manual')
    assert case['answer_judgement']['verdict'] == 'pass'
    assert case['execution_verification']['status'] == ('verified' if complete_receipts else 'unverifiable')
    assert len(deps.submissions) == 1
    if kind in ('trailing_comma', 'bom_and_trailing_commas', 'fenced_arguments', 'decoded_arguments',
                'encoded_arguments', 'content_only', 'content_with_empty_tool_calls'):
        assert len(calls) == 1
    elif kind == 'missing_execution_then_invalid_review':
        assert len(calls) == 3
        assert calls[1]['messages'][1] == calls[2]['messages'][1]
        assert 'ground_truth' not in json.loads(calls[2]['messages'][1]['content'])
        assert set(calls[2]) == {'model', 'messages'}
    else:
        assert len(calls) == 2
        assert calls[0]['messages'][1] == calls[1]['messages'][1]
        assert set(calls[1]) == {'model', 'messages'}
        assert '直接返回一个 JSON 对象' in calls[1]['messages'][0]['content']
    sent = json.loads(calls[0]['messages'][1]['content'])['execution_evidence']
    assert [r['id'] for r in sent['receipts']] == (
        ['synthetic-call-0', 'synthetic-call-1'] if complete_receipts else ['synthetic-call-1'])


def test_protocol_failure_diagnostics_and_resume_keep_the_original_answer(environment, caplog):
    client, _, deps, _ = environment
    original = deps.json
    requests = []
    invalid = True

    def score(method, base, path, **kwargs):
        request = kwargs.get('json') or {}
        if path != '/chat/completions':
            return original(method, base, path, **kwargs)
        user = json.loads(request['messages'][1]['content'])
        if user.get('question') != '仅依据题干，计算 1+1。':
            return original(method, base, path, **kwargs)
        requests.append(request['messages'][1])
        if not invalid:
            return original(method, base, path, **kwargs)
        if 'tool_choice' not in request:
            return {'choices': [{'finish_reason': 'length',
                                 'message': {'content': '{"reason": "synthetic-diagnostic",'}}]}
        return {'choices': [{'message': {'tool_calls': [{'function': {
            'name': 'submit_verdict', 'arguments': '{"reason": "synthetic-diagnostic" "verdict": "pass"}',
        }}]}}]}

    deps.json = score
    run = start(client, preparation(client), [('仅依据题干，计算 1+1。', '2')], 'synthetic_judge_resume')
    path = f"/evaluation/api/runs/{run['id']}"
    def status():
        return client.get(path).json()['status']

    until(lambda: status() == 'interrupted')
    failed = client.get(f'{path}/results/0/answer').json()
    assert failed['status'] == 'judge_error'
    assert failed['error']['code'] == 'judge_protocol'
    assert failed['error']['details']['kind'] == 'invalid_json'
    assert failed['error']['details']['first_failure']['kind'] == 'invalid_json'
    assert failed['error']['details']['first_failure']['field'] == 'arguments'
    assert failed['error']['details']['field'] == 'content'
    assert failed['error']['details']['finish_reason'] == 'length'
    assert failed['error']['details']['position'] > 0
    assert run['id'] in caplog.text
    assert 'synthetic-diagnostic' not in caplog.text
    assert len(requests) == 2

    invalid = False
    assert client.post(f'{path}/resume', json={}).status_code == 200
    until(lambda: status() == 'completed')
    result = client.get(f'{path}/results/0/answer').json()
    assert result['judgement']['verdict'] == 'pass'
    assert result['answer'] == failed['answer']
    assert len(deps.submissions) == 1
    assert len(requests) == 3 and requests[0] == requests[2]


def test_explicit_mode_validation_and_frozen_snapshot(environment):
    client, _, _, _ = environment
    payload = {'name': 'Synthetic explicit mode', 'cases': [{'question': 'Synthetic records?', 'reference': '2', 'execution_mode': 'business_query'}]}
    created = client.post('/evaluation/api/eval-sets', json=payload).json()
    prep = preparation(client)
    response = client.post('/evaluation/api/runs', json={'request_id': 'synthetic_frozen', 'preparation_id': prep['id'], 'eval_set_id': created['id']})
    rid = response.json()['id']
    current = client.get(f"/evaluation/api/eval-sets/{created['id']}").json()
    payload['cases'][0]['execution_mode'] = 'reasoning_only'
    assert client.put(f"/evaluation/api/eval-sets/{created['id']}", json={**payload, 'revision': current['revision']}).status_code == 200
    settled(client, rid)
    case = client.get(f'/evaluation/api/runs/{rid}/results/0/answer').json()
    assert case['execution_requirement']['mode'] == 'business_query'
    payload['cases'][0]['execution_mode'] = 'invalid'
    assert client.post('/evaluation/api/eval-sets', json=payload).status_code == 422
