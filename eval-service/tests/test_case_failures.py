"""Cases without an answer explain consumer's reason; all identities, runs and errors are synthetic."""
import json
import time
from functools import partial

import pytest

from evaluation import execution
from test_evaluation import environment, preparation, run, wait


def remote_result(deps, payload):
    original = deps.json

    def dependency(method, base, path, **kwargs):
        if path.startswith('/agentic/runs/') and method == 'GET':
            return payload
        return original(method, base, path, **kwargs)

    deps.json = dependency


@pytest.mark.parametrize('payload,code,expected', [
    ({'status': 'failed', 'error': {'error_code': 'TOOL_LOOP_STOPPED', 'message': 'Synthetic repeated tool failure'}},
     'consumer_run_failed', '问答执行失败（TOOL_LOOP_STOPPED）：Synthetic repeated tool failure'),
    ({'status': 'failed', 'error': {'error_code': 'SERVICE_RESTARTED', 'message': 'Execution failed'}},
     'consumer_run_failed', '问答执行失败（SERVICE_RESTARTED）'),
    ({'status': 'failed'}, 'consumer_run_failed', '问答执行失败（UNKNOWN）'),
    ({'status': 'completed', 'result': {'content': ''}}, 'consumer_empty_answer', '问答已完成，未收到可判分的回答'),
    ({'status': 'awaiting_input'}, 'consumer_awaiting_input', '问答正在等待用户补充信息，评测无法继续此用例'),
])
def test_execution_errors_carry_consumer_reason(environment, monkeypatch, payload, code, expected):
    client, app, deps, cfg = environment
    if payload['status'] == 'awaiting_input':
        judge = app.state.engine.judge
        monkeypatch.setattr(judge, 'profile', partial(judge.profile, rule_version='2'))
    remote_result(deps, payload)
    record = run(client, preparation(client))
    wait(client, record['id'])
    listed = client.get(f"/evaluation/api/runs/{record['id']}/results").json()['items'][0]
    assert listed['status'] == 'execution_error'
    assert listed['error']['code'] == code and listed['error']['message'] == expected
    answer = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    assert answer['error']['message'] == expected


def test_long_consumer_messages_are_bounded(environment):
    client, app, deps, cfg = environment
    remote_result(deps, {'status': 'failed', 'error': {'error_code': 'SYNTHETIC', 'message': 'x' * 5000}})
    record = run(client, preparation(client))
    wait(client, record['id'])
    answer = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    assert len(answer['error']['message']) <= 1100
    listed = client.get(f"/evaluation/api/runs/{record['id']}/results").json()['items'][0]
    assert len(listed['error']['message']) == 256


@pytest.mark.parametrize('payload,event_metadata,expected,code', [
    ({'status': 'awaiting_input', 'pending_interaction': {'prompt': 'Provide synthetic field A'}},
     {}, 'unverifiable', 'consumer_awaiting_input'),
    ({'status': 'failed', 'error': {'error_code': 'missing_arguments', 'message': 'Missing synthetic field A'}},
     {}, 'missing_input', 'consumer_missing_input'),
    ({'status': 'completed', 'result': {'content': 'Verified partial answer', 'incomplete_reason': 'tool_failure_loop'}},
     {}, 'incomplete', 'tool_failure_loop'),
    ({'status': 'completed', 'result': {'content': 'Blocked explanation'}},
     {'incomplete_reason': 'answer_incomplete'}, 'incomplete', 'answer_incomplete'),
    ({'status': 'completed', 'result': {'content': 'Truncated answer', 'recovery': {'action': 'continue'}}},
     {}, 'incomplete', 'continuation_required'),
])
def test_legacy_structured_blockers_skip_judge(environment, monkeypatch, payload, event_metadata, expected, code):
    client, app, deps, _ = environment
    judge = app.state.engine.judge
    monkeypatch.setattr(judge, 'profile', partial(judge.profile, rule_version='3'))
    remote_result(deps, payload)
    if event_metadata:
        event = {'seq': 1, 'event_type': 'turn.finished', 'payload': event_metadata}
        deps.events = f'data: {json.dumps(event)}\n\n'
    record = run(client, preparation(client))
    wait(client, record['id'])
    case = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    report = client.get(f"/evaluation/api/runs/{record['id']}/report").json()
    assert case['status'] == 'manual'
    assert case['answer_admission']['status'] == expected and case['answer_admission']['code'] == code
    assert report['counts']['manual'] == 1 and report['judged'] == 0
    assert len(deps.judge_calls) == 1  # Only preflight.


def test_case_without_reference_skips_the_case_judge(environment):
    client, _, deps, _ = environment
    prep = preparation(client)
    cases = client.post('/evaluation/api/eval-sets', json={
        'name': 'Synthetic set', 'cases': [{'question': 'Synthetic question'}],
    }).json()
    response = client.post('/evaluation/api/runs', json={
        'request_id': 'run_demo', 'preparation_id': prep['id'], 'eval_set_id': cases['id'],
    })
    assert response.status_code == 202
    rid = response.json()['id']
    assert wait(client, rid)['status'] == 'completed'
    case = client.get(f'/evaluation/api/runs/{rid}/results/0/answer').json()
    assert case['status'] == 'manual' and case['answer'] == '2'
    assert 'answer_admission' not in case
    assert len(deps.judge_calls) == 1  # Only preflight.


@pytest.mark.parametrize('admission,answer,case_status,judged', [
    ('unnecessary_clarification', '请先确认是否按题干给出的规则计算？', 'manual', 0),
    ('missing_input', '缺少必须输入的合成字段 A，因此无法计算。', 'manual', 0),
    ('answer', '结果为 2。需要了解计算过程吗？', 'settled', 1),
])
def test_legacy_prose_followup_is_classified_separately_from_verdict(
        environment, monkeypatch, admission, answer, case_status, judged):
    client, app, deps, _ = environment
    judge = app.state.engine.judge
    monkeypatch.setattr(judge, 'profile', partial(judge.profile, rule_version='3'))
    original = deps.json

    def dependency(method, base, path, **kwargs):
        response = original(method, base, path, **kwargs)
        if path.startswith('/agentic/runs/') and method == 'GET':
            response['result']['content'] = answer
        if path == '/chat/completions' and '合成协议检查' not in kwargs['json']['messages'][1]['content']:
            assert 'answer_admission' in kwargs['json']['tools'][0]['function']['parameters']['required']
            call = response['choices'][0]['message']['tool_calls'][0]['function']
            value = json.loads(call['arguments'])
            value['answer_admission']['status'] = admission
            # A verdict returned alongside a blocker cannot enter the report.
            call['arguments'] = json.dumps(value)
        return response

    deps.json = dependency
    record = run(client, preparation(client))
    wait(client, record['id'])
    case = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    assert case['status'] == case_status
    assert bool(case.get('judgement')) == bool(judged)
    if not judged:
        assert case['answer_admission']['status'] == admission


@pytest.mark.parametrize('reason,answer,verdict,status', [
    ('answer_validation_failed', 'Should I continue looking up the value?', 'fail', 'settled'),
    ('answer_validation_failed', 'The value is 3.', 'fail', 'settled'),
    ('answer_validation_failed', 'The value is 2.', 'pass', 'settled'),
    ('model_output_truncated', 'The value is 2. The explanation is', 'pass', 'settled'),
    ('model_output_truncated', 'The value is', None, 'manual'),
])
def test_revised_scoring_uses_saved_answer(environment, reason, answer, verdict, status):
    client, _, deps, _ = environment
    original = deps.json
    scored = []

    def dependency(method, base, path, **kwargs):
        response = original(method, base, path, **kwargs)
        if path.startswith('/agentic/runs/') and method == 'GET':
            response['result'].update(content=answer, incomplete_reason=reason)
        if path == '/chat/completions':
            item = json.loads(kwargs['json']['messages'][1]['content'])
            if item['answer'] == answer:
                scored.append(answer)
                assert item.get('answer_truncated', False) == (reason == 'model_output_truncated')
                call = response['choices'][0]['message']['tool_calls'][0]['function']
                call['arguments'] = json.dumps({'verdict': verdict or 'incomplete', 'reason': 'Synthetic judgement'})
        return response

    deps.json = dependency
    record = run(client, preparation(client))
    wait(client, record['id'])
    case = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    assert case['status'] == status and case['answer'] == answer
    assert (case.get('judgement') or {}).get('verdict') == verdict
    assert scored == [answer]


@pytest.mark.parametrize('selection,code', [
    ({'ontology_id': 'another_package', 'version': '0.1.1'}, 'consumer_ontology_mismatch'),
    ({'ontology_id': 'knowledge_package_demo', 'version': '0.1.2'}, 'consumer_ontology_mismatch'),
    (None, 'consumer_ontology_unverified'),
])
def test_declines_to_score_unverified_package(environment, selection, code):
    client, _, deps, _ = environment
    remote_result(deps, {'status': 'completed', 'result': {'content': '2', 'ontology_selection': selection}})
    record = run(client, preparation(client))
    wait(client, record['id'])
    case = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    assert case['status'] == 'execution_error' and case['error']['code'] == code
    assert len(deps.judge_calls) == 1


PREPARE_FAILED = {'status': 'failed', 'error': {'error_code': 'SESSION_PREPARE_FAILED', 'message': '会话运行状态准备失败'}}


def prepare_failures(deps, monkeypatch, failing, delay=0):
    """Remote runs listed in ``failing`` end before they start; records each submission and requested retry delay."""
    original, submitted, delays = deps.json, [], []

    def dependency(method, base, path, **kwargs):
        if path == '/agentic/runs' and method == 'POST':
            submitted.append((kwargs['headers']['Idempotency-Key'], kwargs['json']['session_id']))
        if path.startswith('/agentic/runs/') and method == 'GET' and path.rsplit('/', 1)[1] in failing:
            return failing[path.rsplit('/', 1)[1]]
        return original(method, base, path, **kwargs)

    deps.json = dependency
    monkeypatch.setattr(execution, 'retry_delay', lambda attempt: delays.append(attempt) or delay)
    return submitted, delays


def test_failed_session_preparation_is_retried_in_a_new_session(environment, monkeypatch):
    client, app, deps, cfg = environment
    submitted, delays = prepare_failures(deps, monkeypatch, {'remote_1': PREPARE_FAILED, 'remote_2': PREPARE_FAILED})
    record = run(client, preparation(client))
    result = wait(client, record['id'])
    assert result['status'] == 'completed', result
    rid = record['id']
    assert submitted == [(f'{rid}-0-t0', f'eval-{rid}-0-t0'), (f'{rid}-0-t0-a1', f'eval-{rid}-0-t0-a1'), (f'{rid}-0-t0-a2', f'eval-{rid}-0-t0-a2')]
    assert delays == [1, 2]
    assert all(body['supports_user_interaction'] is False and body['arguments'] == {
        'selected_ontology_id': 'knowledge_package_demo', 'selected_ontology_version': '0.1.1'
    } for body in deps.run_requests.values())
    case = client.get(f'/evaluation/api/runs/{rid}/results/0/answer').json()
    assert case['status'] == 'settled' and case['attempt'] == 2 and case['remote_id'] == 'remote_3'
    assert case['evidence']['remote_run_id'] == 'remote_3'


def test_failed_session_preparation_gives_up_after_six_submissions(environment, monkeypatch):
    client, app, deps, cfg = environment
    # Older consumers carry no error code; the message alone identifies the failure.
    legacy = {'status': 'failed', 'error': {'message': '会话运行状态准备失败'}}
    submitted, delays = prepare_failures(deps, monkeypatch, {f'remote_{n}': legacy for n in range(1, 8)})
    record = run(client, preparation(client))
    wait(client, record['id'])
    assert len(submitted) == execution.SESSION_ATTEMPTS == 6
    assert len({session for _, session in submitted}) == 6 and delays == [1, 2, 3, 4, 5]
    case = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    assert case['status'] == 'execution_error'
    assert case['error']['message'] == '问答执行失败（UNKNOWN）：会话运行状态准备失败（已换新会话重试 5 次）'


def test_other_consumer_failures_are_not_retried(environment, monkeypatch):
    client, app, deps, cfg = environment
    other = {'status': 'failed', 'error': {'error_code': 'TOOL_LOOP_STOPPED', 'message': 'Synthetic repeated tool failure'}}
    submitted, delays = prepare_failures(deps, monkeypatch, {'remote_1': other})
    record = run(client, preparation(client))
    wait(client, record['id'])
    assert len(submitted) == 1 and delays == []
    case = client.get(f"/evaluation/api/runs/{record['id']}/results/0/answer").json()
    assert case['status'] == 'execution_error' and 'attempt' not in case


def test_cancelling_during_retry_wait_submits_nothing_more(environment, monkeypatch):
    client, app, deps, cfg = environment
    submitted, delays = prepare_failures(deps, monkeypatch, {'remote_1': PREPARE_FAILED}, delay=30)
    record = run(client, preparation(client))
    rid = record['id']
    for _ in range(200):
        if delays: break
        time.sleep(.02)
    assert client.post(f'/evaluation/api/runs/{rid}/cancel', json={}).status_code == 200
    result = wait(client, rid, statuses=('cancelled',))
    assert result['status'] == 'cancelled'
    assert len(submitted) == 1
    assert client.get(f'/evaluation/api/runs/{rid}/results/0/answer').json()['status'] == 'cancelled'


def test_retry_delay_doubles_up_to_thirty_seconds_with_jitter():
    assert all(1.6 <= execution.retry_delay(1) <= 2.4 for _ in range(50))
    assert all(6.4 <= execution.retry_delay(3) <= 9.6 for _ in range(50))
    assert all(24 <= execution.retry_delay(n) <= 36 for n in (5, 9) for _ in range(50))
