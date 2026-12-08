"""Evidence gates for query-required data cases; never trust the answer's process narrative."""
import json
import re

from .artifacts import redact
from .core import Failure

RULE_VERSION = 'query-evidence-v1'
REQUIREMENTS = ('auto', 'business_query', 'reasoning_only')
MAX_RECEIPTS = 20
MAX_DERIVATIONS = 4
PREVIEW_CHARS = 2000
# Match the consumer's event output budget for complete query receipts used by Judge.
QUERY_EVIDENCE_CHARS = 4096
QUERY_DIAGNOSTICS = frozenset(('action_contract', 'evidence_capability', 'runtime_evidence'))
QUERY = re.compile(r'(?:查询|查阅|检索|读取|获取|查找|查数|查库).{0,16}(?:业务数据|配套.{0,6}数据|数据库|数据表|记录)|'
                   r'(?:query|search|retrieve|fetch|read|look up).{0,32}(?:business data|database|records|dataset)', re.I | re.S)
EXEMPT = re.compile(r'无需(?:查询|查库)|不(?:需要|要)(?:查询|查库)|独立假设|纯规则|仅(?:依据|根据)题干|'
                    r'no (?:database|query)|hypothetical scenario|reasoning.only', re.I)


def requirement(question, configured='auto'):
    if configured not in REQUIREMENTS:
        raise Failure('execution_requirement_invalid', '执行要求须为 auto、business_query 或 reasoning_only', 422)
    if configured != 'auto':
        return {'mode': configured, 'source': 'explicit', 'rule_version': RULE_VERSION}
    if EXEMPT.search(question):
        # A conflict is not permission to guess which part the user meant.
        mode = 'ambiguous' if QUERY.search(EXEMPT.sub('', question)) else 'reasoning_only'
    else:
        mode = 'business_query' if QUERY.search(question) else 'reasoning_only'
    return {'mode': mode, 'source': 'auto', 'rule_version': RULE_VERSION}


def object_value(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            pass
    return {}


def bounded(value, limit=PREVIEW_CHARS):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = redact(text)
    return text[:limit], len(text) > limit


def terminal_metadata(payload):
    result = {}
    reason = payload.get('incomplete_reason')
    if isinstance(reason, str) and re.fullmatch(r'[a-zA-Z0-9_:-]{1,100}', reason):
        result['incomplete_reason'] = reason
    elif reason:
        result['incomplete_reason'] = 'unspecified'
    selection = object_value(payload.get('ontology_selection'))
    if all(isinstance(selection.get(key), str) and selection[key] for key in ('ontology_id', 'version')):
        result['ontology_selection'] = {key: redact(selection[key])[:256] for key in ('ontology_id', 'version')}
    recovery = object_value(payload.get('recovery'))
    if recovery.get('action') == 'continue':
        result['recovery_available'] = True
    return result


def evidence_omitted(payload, fields, *, precise):
    omitted = payload.get('omitted')
    if not omitted and not payload.get('truncated'):
        return False
    if not precise:
        return True
    affected = object_value(omitted).get('affected_fields')
    if not isinstance(affected, list) or not affected or any(not isinstance(name, str) for name in affected):
        return True
    return bool(fields.intersection(affected))


def script_derivation(start, payload):
    status = str(payload.get('status') or '').lower()
    if status not in ('completed', 'success') or payload.get('error') or payload.get('error_code'):
        return None
    if payload.get('output_truncated') or evidence_omitted(payload, {'output_preview'}, precise=True):
        return None
    if evidence_omitted(start, {'input_preview', 'input'}, precise=True):
        return None
    args = object_value(start.get('input_preview', start.get('input')))
    result = object_value(payload.get('output_preview'))
    if not args or not result or result.get('error'):
        return None
    inputs, inputs_cut = bounded(args)
    outputs, outputs_cut = bounded(result)
    if inputs_cut or outputs_cut or result.get('success') is False:
        return None
    return {'tool': 'execute_script', 'input': inputs, 'output': outputs}


def collect(events, *, precise=False):
    """All events contribute to counts; only 20 bounded receipts enter Judge context.

    A complete replay starts at seq 1, has no gaps, closes every tool call and has a terminal turn.
    Receipt previews are evidence only, never model instructions. A truncated receipt cannot prove sufficiency.
    """
    started, receipts, derivations = {}, [], []
    sequences, terminal = [], False
    terminal_info = {}
    uncertain, failed, successful, omitted = False, 0, 0, 0
    for event in events:
        seq = event.get('seq')
        if isinstance(seq, int):
            sequences.append(seq)
        else:
            uncertain = True
        kind = event.get('event_type')
        payload = object_value(event.get('payload'))
        key = str(payload.get('tool_call_id') or '')
        if kind in ('run.completed', 'run.failed', 'run.cancelled', 'turn.finished'):
            terminal = True
            terminal_info = terminal_metadata(payload)
        if kind == 'tool.started':
            if not key or key in started:
                uncertain = True
            started[key] = payload
        if kind != 'tool.finished':
            continue
        start = started.pop(key, None)
        if start is None:
            uncertain = True
            start = {}
        name = str(payload.get('name') or payload.get('tool_name') or start.get('name') or start.get('tool_name') or '')
        audit = object_value(payload.get('business_query_audit'))
        if precise and name == 'execute_script' and len(derivations) < MAX_DERIVATIONS:
            derivation = script_derivation(start, payload)
            if derivation:
                derivations.append(derivation)
        # Nested script queries count only when the runtime emits the same structured audit.
        if name != 'business_data_search' and not audit:
            continue
        raw_args = start.get('input_preview', start.get('input'))
        args = object_value(raw_args)
        action = str(audit.get('action') or args.get('action') or 'query')
        if action not in ('query', 'search', 'lookup_values'):
            continue
        output = object_value(payload.get('output_preview'))
        status = str(payload.get('status') or '').lower()
        presentation = object_value(payload.get('presentation'))
        routing_denied = name == 'business_data_search' and (
            presentation.get('kind') == 'query_skipped'
            and presentation.get('code') == 'ACTION_TASK_MISMATCH'
        )
        if name == 'business_data_search' and action == 'lookup_values' and status == 'skipped':
            # An intercepted action closes the call without provider evidence.
            continue
        error = payload.get('error_code') or payload.get('error') or output.get('error_code') or audit.get('error_code')
        is_failed = status in ('error', 'failed') or bool(error) or audit.get('status') == 'error'
        is_success = status in ('completed', 'success') and not is_failed
        if is_failed:
            failed += 1
        elif is_success:
            successful += 1
        else:
            uncertain = True
        input_text, input_cut = bounded(args)
        output_value = payload.get('output_preview', '')
        output_limit = PREVIEW_CHARS
        if action == 'query' and output and not payload.get('output_truncated'):
            # Judge uses the query result and its anchors; diagnostic envelopes
            # are available in the original trace.
            output_value = {key: value for key, value in output.items() if key not in QUERY_DIAGNOSTICS}
            if precise:
                output_value = json.dumps(output_value, ensure_ascii=False, separators=(',', ':'))
                output_limit = QUERY_EVIDENCE_CHARS
        output_text, output_cut = bounded(output_value, output_limit)
        sanitization = object_value(event.get('sanitization'))
        truncated = any((input_cut, output_cut, payload.get('output_truncated'), not args,
                         evidence_omitted(start, {'input_preview', 'input'}, precise=precise),
                         evidence_omitted(payload, {'output_preview', 'output_truncated'}, precise=precise),
                         output.get('truncated'), sanitization.get('sensitive_fields_redacted')))
        receipt = {'id': key[:128] or f'event-{seq}', 'tool': name[:64], 'action': action,
                   'status': 'failed' if is_failed else 'completed' if is_success else 'unknown',
                   'input': input_text, 'output': output_text, 'truncated': truncated}
        if routing_denied:
            receipt['routing_denied'] = True
        if audit:
            receipt['audit'] = {}
            for field in ('status', 'entity', 'action', 'record_count', 'plan_digest', 'request_digest', 'error_code'):
                receipt['audit'][field] = redact(str(audit.get(field) or ''))[:256]
        # Successful tool status alone does not establish that a query really executed.
        anchors = output.get('evidence')
        anchored = isinstance(anchors, list) and any(isinstance(a, dict) and a.get('query_digest') for a in anchors)
        receipt['query_confirmed'] = bool(audit.get('plan_digest')) or anchored
        if len(receipts) < MAX_RECEIPTS:
            receipts.append(receipt)
        else:
            omitted += 1
    continuous = sequences == list(range(1, len(sequences) + 1)) and bool(sequences)
    complete = continuous and terminal and not started and not uncertain
    return {'trace_complete': complete, 'query_successes': successful, 'query_failures': failed,
            'receipts': receipts, 'omitted_receipts': omitted, 'tool_availability': 'not_recorded',
            **({'derivations': derivations} if complete and derivations else {}),
            'rule_version': RULE_VERSION, **({'terminal': terminal_info} if terminal_info else {})}


def check(requirement, evidence, *, distinguish_routing=False):
    mode = requirement['mode']
    if mode == 'reasoning_only':
        return {'status': 'not_required', 'reason': '本题不要求业务取数', 'rule_version': RULE_VERSION}
    if mode == 'ambiguous':
        return {'status': 'unverifiable', 'reason': '题目执行要求存在歧义，请确认查询要求', 'rule_version': RULE_VERSION}
    evidence = evidence or {}
    success = evidence.get('query_successes', 0)
    failures = evidence.get('query_failures', 0)
    receipts = evidence.get('receipts', [])
    if distinguish_routing:
        failures -= sum(bool(r.get('routing_denied')) for r in receipts)
    if not success and failures > 0:
        status, reason = 'query_failed', '业务查询调用失败；请先诊断工具或数据源，不能据此自动修改知识包'
    elif not evidence.get('trace_complete'):
        status, reason = 'unverifiable', '执行轨迹缺失或不完整，无法核实必要查询'
    elif not success:
        if distinguish_routing and any(r.get('routing_denied') for r in receipts):
            if evidence.get('omitted_receipts') or any(r.get('truncated') for r in receipts):
                status, reason = 'unverifiable', '查询被跳过且回执不完整，无法核实该查询是否必要'
            else:
                status, reason = 'review', '查询被相关性审查跳过，需核对该查询是否必要'
        else:
            status, reason = 'missing_query', '完整执行轨迹未记录必要业务查询；工具是否提供尚无证据，不能归责于模型'
    else:
        usable = [r for r in receipts if r['status'] == 'completed' and r['query_confirmed']]
        complete = [r for r in usable if not r['truncated']]
        legacy_evidence_incomplete = not distinguish_routing and len(complete) != len(usable)
        if not complete or evidence.get('omitted_receipts') or legacy_evidence_incomplete:
            status, reason = 'unverifiable', '查询回执缺失、截断或超出取证上限，无法确认关键事实依据'
        else:
            status, reason = 'review', '查询已执行，仍需核对取数与题目及关键判断的对应关系'
    return {'status': status, 'reason': reason, 'rule_version': RULE_VERSION}


def blocked_query(evidence, assessment):
    assessment = assessment or {}
    if assessment.get('status') != 'routing_blocked' or not str(assessment.get('reason') or '').strip():
        return None
    if not evidence or not evidence.get('trace_complete') or evidence.get('omitted_receipts'):
        return None
    receipts = {r['id'] for r in evidence.get('receipts', [])
                if r.get('routing_denied') and not r.get('truncated')}
    refs = assessment.get('receipt_ids') or []
    if not refs or not set(refs) <= receipts:
        return None
    return {'status': 'query_failed', 'reason': '必要查询未执行：' + assessment['reason'],
            'receipt_ids': refs, 'rule_version': RULE_VERSION}


def successful_receipt_ids(evidence):
    return {r['id'] for r in (evidence or {}).get('receipts', [])
            if r['status'] == 'completed' and r['query_confirmed'] and not r['truncated']}


def valid_assessment(evidence, assessment):
    if not assessment or not assessment.get('reason'):
        return False
    status = assessment.get('status')
    references = assessment.get('receipt_ids')
    if not isinstance(references, list) or not all(isinstance(ref, str) for ref in references):
        return False
    refs = set(references)
    if status == 'supported':
        return bool(refs) and refs <= successful_receipt_ids(evidence)
    if status == 'routing_blocked':
        return blocked_query(evidence, assessment) is not None
    available = {r['id'] for r in evidence.get('receipts', []) if not r['truncated']}
    return status in ('unsupported', 'unverifiable') and refs <= available


def needs_second_opinion(evidence, assessment):
    if assessment['status'] == 'supported':
        # Verify script inputs independently of the reference answer.
        return bool(evidence.get('derivations'))
    return (assessment['status'] == 'unverifiable' and bool(successful_receipt_ids(evidence))
            and not any(r['truncated'] for r in evidence['receipts']))


def finalize(answer_judgement, verification, evidence, assessment=None, *, revised=False):
    """A model pass never bypasses an execution gate; non-business outcomes use existing manual/error states."""
    gate = dict(verification)
    if gate['status'] == 'not_required':
        return answer_judgement, gate, 'settled'
    if gate['status'] == 'review':
        assessment = assessment or {}
        refs = assessment.get('receipt_ids') or []
        valid = successful_receipt_ids(evidence)
        valid_refs = isinstance(refs, list) and all(isinstance(ref, str) for ref in refs)
        cited = valid_refs and bool(refs) and set(refs) <= valid
        supported = assessment.get('status') == 'supported' and cited and bool(assessment.get('reason'))
        if supported:
            gate.update(status='verified', reason=assessment.get('reason') or '查询依据及必要判断已核对', receipt_ids=refs)
            return answer_judgement, gate, 'settled'
        if assessment.get('status') == 'unsupported':
            gate.update(status='unsupported', reason=assessment.get('reason') or '查询依据不支持关键事实或必要判断')
        elif revised and assessment.get('status') == 'unverifiable' and valid_assessment(evidence, assessment):
            gate.update(status='unverifiable', reason=assessment['reason'])
        else:
            gate.update(status='unverifiable', reason='判分模型未提供有效的执行依据核验结论及回执引用')
    # Insufficient execution evidence cannot turn an independently wrong answer into manual review.
    if revised and gate['status'] != 'query_failed' and answer_judgement['verdict'] == 'fail':
        return answer_judgement, gate, 'settled'
    reason = gate['reason'] + '；答案判定：' + answer_judgement['verdict'] + '。' + answer_judgement['reason']
    if gate['status'] in ('missing_query', 'unsupported'):
        return {'verdict': 'fail', 'reason': reason[:4000], 'source': 'execution_gate'}, gate, 'settled'
    return None, gate, 'execution_error' if gate['status'] == 'query_failed' else 'manual'
