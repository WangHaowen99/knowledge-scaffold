"""Deterministic, receipt-bound evaluation of relational MCP tools."""
import json
import re
import time
import uuid

from . import workspace_sources
from .core import Failure, digest
from .mapping_extension import effective_digest


def valid_order(checks):
    if 'unordered_by' not in checks:
        return True
    fields = checks['unordered_by']
    return (isinstance(fields, list) and bool(fields) and 'rows' in checks and 'result' not in checks
            and all(isinstance(field, str) and field for field in fields) and len(set(fields)) == len(fields)
            and isinstance(checks['rows'], list) and all(isinstance(row, dict) and all(
                row.get(field) is not None for field in fields) for row in checks['rows']))


def matches(actual, checks, key):
    if key == 'unordered_by':
        return True
    if key not in actual:
        return False
    if key != 'rows' or 'unordered_by' not in checks:
        return digest(actual[key]) == digest(checks[key])
    fields = checks['unordered_by']
    if not all(isinstance(row, dict) and all(row.get(field) is not None for field in fields) for row in actual[key]):
        return False
    def normalized(rows):
        return sorted((digest([row[field] for field in fields]), digest(row)) for row in rows)
    return normalized(actual[key]) == normalized(checks[key])


def definition(body):
    cases = body.get('cases')
    if (set(body) - {'name', 'execution_kind', 'revision', 'cases'} or not isinstance(cases, list)
            or not 1 <= len(cases) <= 500):
        raise Failure('definition_invalid', '请提供 1–500 条 MCP 用例', 422)
    rows, seen = [], set()
    for index, case in enumerate(cases):
        if isinstance(case, dict) and set(case) == {'case_id', 'steps', 'assertions'}:
            key, steps, checks = case['case_id'], case['steps'], case['assertions']
            if (not isinstance(key, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', key) or key in seen
                    or not isinstance(steps, list) or not 2 <= len(steps) <= 10 or not isinstance(checks, dict)
                    or not checks or set(checks) - {'rows', 'row_count', 'unique_by', 'unordered_by'} or not valid_order(checks)
                    or ('rows' in checks and not isinstance(checks['rows'], list))
                    or ('row_count' in checks and (type(checks['row_count']) is not int or checks['row_count'] < 0))
                    or ('unique_by' in checks and (not isinstance(checks['unique_by'], list) or not checks['unique_by']
                        or any(not isinstance(field, str) or not field for field in checks['unique_by'])))
                    or any(not isinstance(step, dict) or set(step) != {'tool','arguments','assertions'} for step in steps)):
                raise Failure('case_invalid', '多步工具题需要 2–10 步及跨页断言', 422)
            definition(dict(name=body['name'], cases=[dict(step, case_id=str(number)) for number, step in enumerate(steps)]))
            if any('error_code' in step['assertions'] for step in steps):
                raise Failure('case_invalid', '预期错误请使用独立工具题', 422)
            if 'unordered_by' in checks and any(step['tool'] == 'sorted_search' for step in steps):
                raise Failure('case_invalid', '排序查询的跨页结果必须按顺序比较', 422)
            seen.add(key)
            rows.append(dict(case, id=str(index), tool='steps', question=f'{key} · {len(steps)} 步',
                             reference=json.dumps(checks, ensure_ascii=False)))
            continue
        if not isinstance(case, dict) or set(case) != {'case_id', 'tool', 'arguments', 'assertions'}:
            raise Failure('case_invalid', 'MCP 工具题与问答题不能混用', 422)
        key, tool, arguments, checks = (case[name] for name in ('case_id', 'tool', 'arguments', 'assertions'))
        if (not isinstance(key, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', key) or key in seen
                or tool not in ('property_filter', 'sorted_search', 'count_search', 'aggregate_search', 'get_edges_schema', 'get_relation_types')
                or not isinstance(arguments, dict) or 'ontology_id' in arguments or not isinstance(checks, dict)
                or not checks or set(checks) - {'rows', 'row_count', 'result', 'mapping_used', 'unordered_by', 'error_code'}
                or not valid_order(checks) or ('unordered_by' in checks and tool == 'sorted_search')
                or ('error_code' in checks and (len(checks) != 1 or not isinstance(checks['error_code'], str)
                    or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,99}', checks['error_code'])))
                or not checks.keys() & {'rows', 'row_count', 'result', 'error_code'} or checks.get('mapping_used', True) is not True
                or ('rows' in checks and not isinstance(checks['rows'], list))
                or ('row_count' in checks and (type(checks['row_count']) is not int or checks['row_count'] < 0))):
            raise Failure('case_invalid', '请检查工具名称、题目标识和结果断言', 422)
        seen.add(key)
        rows.append(dict(case, id=str(index), question=f'{key} · {tool}', reference=json.dumps(checks, ensure_ascii=False)))
    if sum(len(row.get('steps', [None])) for row in rows) > 500:
        raise Failure('case_invalid', '一次运行最多 500 个工具步骤', 422)
    return dict(name=body['name'], execution_kind='mcp', cases=rows)


def freeze(store, owner, body, source, base, packages, token, raw):
    from .mapping_drafts import definitions, definition_hashes
    target = source['target']
    if (body.execution_kind not in target['execution_kinds'] or body.workspace_id or base['kind'] != 'release'
            or (body.execution_kind == 'mcp') != (source['workspace_ref']['purpose'] == 'search')):
        raise Failure('capability_missing', '运行方式与生效目标不一致', 422)
    if body.mapping_id:
        if body.draft_id or body.draft_revision is not None:
            raise Failure('invalid_mapping', '只能指定一个映射版本', 422)
        path = f"/api/packages/{base['ontology_id']}/mappings/{workspace_sources.identifier(body.mapping_id)}"
        version = packages.call('GET', path, token)
        if (version['status'] not in ('tested', 'verified') or version['mode'] not in target['mapping_modes']
                or (version.get('family_id') and (version['base_release_id'] != base['release_id']
                    or version['base_digest'].removeprefix('sha256:') != base['package_digest']))
                or any(version.get(key) != value for key, value in definition_hashes(definitions(raw)).items())):
            raise Failure('mapping_required', '当前发布版本不兼容，等待确认 mapping', 409)
        mapping = packages.call('GET', path + '/content', token)
        if version['content_digest'] != 'sha256:' + digest(mapping):
            raise Failure('content_corrupt', '映射校验失败', 409)
        effective = effective_digest(version['mode'], version['content_digest'], version.get('binding_extension'), mapping)
        if effective != version.get('effective_digest', version['content_digest']):
            raise Failure('content_corrupt', '操作绑定校验失败', 409)
        return dict(source, check_id=uuid.uuid4().hex, effective_digest=effective, binding_extension=version.get('binding_extension'),
                    mapping_id=body.mapping_id, object_digest=version['object_digest'],
                    **{key: version[key] for key in ('family_id', 'family_name', 'version_label') if key in version},
                    relation_digest=version.get('relation_digest')), mapping
    if not body.draft_id:
        if target.get('mapping_requirement') not in ('not_applicable', 'optional') or body.draft_revision is not None:
            raise Failure('mapping_required', '请选择已试查的草稿或已发布版本', 422)
        return dict(source, check_id=uuid.uuid4().hex, effective_digest='sha256:' + digest(None)), None
    draft = store.get(owner, body.draft_id, 'mapping-drafts')
    if draft.get('family_id'):
        draft['family_name'] = store.get(owner, draft['family_id'], 'mapping-families')['name']
    trial = draft['checks']['trial']
    reference = store.get(owner, draft['data_source_id'], 'data-sources') if draft.get('family_id') else source
    if (draft['revision'] != body.draft_revision or draft['data_source_id'] != reference['id']
            or draft['data_source_revision'] != reference['revision'] or trial['state'] != 'passed'
            or (draft.get('family_id') and draft['mode'] not in target['mapping_modes'])
            or time.time() - trial['checked_at'] > 600 or draft['content_digest'] != trial['content_digest']
            or any(draft['package_ref'][key] != base[key] for key in ('ontology_id', 'release_id', 'package_digest'))):
        raise Failure('check_expired', '草稿、包或数据源发生变化，请重新试查', 409)
    return dict(source, check_id=trial['check_id'], effective_digest=draft.get('effective_digest', draft['content_digest']),
                **{key: draft[key] for key in ('family_id', 'family_name') if key in draft},
                binding_extension=draft.get('binding_extension'), relation_digest=draft.get('relation_digest'),
                object_digest=draft['object_digest'], draft_id=draft['id'], draft_revision=draft['revision']), draft['mapping']


def prepare(engine, owner, run, token):
    source = run['source']
    if engine.store.get(owner, source['id'], 'data-sources')['revision'] != source['revision']:
        raise Failure('target_changed', '评测数据源定义已改变', 409)
    ref = source.get('workspace_ref')
    if ref:
        workspace_sources.resolve(engine.consumer, token, ref)
    raw, release = engine.packages.fetch(run['package_ref'], token)
    if source.get('mapping_id'):
        path = f"/api/packages/{release['ontology_id']}/mappings/{source['mapping_id']}"
        version = engine.packages.call('GET', path, token)
        if version['status'] not in ('tested', 'verified') or version.get('effective_digest', version['content_digest']) != source['effective_digest']:
            raise Failure('mapping_unavailable', '指定的映射已不可用', 409)
    private = engine.consumer.ensure(token, run['id'])
    if run['execution_kind'] == 'qa':
        if run.get('judge') and run['judge'] != engine.judge.profile_for_run(run['judge'], owner=owner):
            raise Failure('configuration_changed', 'Judge 配置已变化', 409)
        profile = engine.consumer.profile(token, private, run.get('model_profile_id', ''))
        if run.get('model') and profile != run['model']:
            raise Failure('configuration_changed', '问答模型配置已变化', 409)
        engine.consumer.install(token, private, raw, release)
        engine.update(owner, run['id'], model=profile, installed=True, workspace=private, managed_workspace=True)
    else:
        engine.consumer.install_hub_release(token, private, release)
        engine.consumer.activate_release(token, private, release)
        engine.update(owner, run['id'], installed=True, workspace=private, managed_workspace=True)
    local = None
    if not ref:
        if source.get('provider') == 'neo4j':
            config = engine.store.decrypt(source['connection'])
            if config.get('ontology_property'):
                config['ontology_value'] = release['ontology_id']
            source = dict(source, connection=engine.store.encrypt(config))
        if run.get('data_ready') and source.get('provider') == 'neo4j' and source.get('import_data'):
            engine.data.graph.ensure_current(run['id'], source, release['ontology_id'])
            source = dict(source, import_data=False)
        local = engine.data.prepare(run['id'], source, run['mapping'], run.get('relations'))
        ref = dict(workspace_id=private, ontology_id=release['ontology_id'], purpose=source.get('purpose', 'business'),
                   target_ref=source['id'], source_revision=source['revision'])
    body = dict(run_id=run['id'], preparation_id=run['preparation_id'], execution_workspace_id=private,
                local_source=local, mapping_id=source.get('mapping_id'), binding_extension=source.get('binding_extension'),
                object_digest=source.get('object_digest'), relation_digest=source.get('relation_digest'),
                workspace_ref=ref, package_ref={key: release[key] for key in ('ontology_id', 'release_id', 'package_digest', 'version')},
                execution_kind=run['execution_kind'], mapping=run['mapping'], effective_digest=source['effective_digest'], check_id=source['check_id'])
    try:
        result = engine.consumer.call('POST', '/evaluation-contexts', token, ref['workspace_id'],
                                      headers=engine.consumer.traffic(), json=body)
    except Failure as exc:
        if source['mode'] == 'dataset' and exc.code == 'trial_failed':
            raise Failure('dataset_query_unavailable', '请检查问答服务的查询入口；保持原数据库不变，修正入口后恢复。',
                          503, 'data_import') from exc
        raise
    snapshot = workspace_sources.identifier(result.get('snapshot_id'))
    if (result.get('state') != 'ready' or result.get('target_ref') != ref['target_ref']
            or run.get('snapshot_id', snapshot) != snapshot):
        raise Failure('context_changed', '评测上下文与冻结目标不匹配', 409)
    return engine.update(owner, run['id'], workspace=private, managed_workspace=True, snapshot_id=snapshot,
                         context_workspace=ref['workspace_id'], data_ready=True)


def execute(consumer, token, run, case):
    if case.get('steps'):
        results, fields, rows, failures, receipts = [], [], [], [], []
        for index, step in enumerate(case['steps'], 1):
            child = execute(consumer, token, run, dict(step, case_id=case['case_id'], step=index, last_step=index == len(case['steps']),
                                                      attempt=case.get('attempt', 0)))
            if child['judgement']['verdict'] != 'pass':
                failures.append(f'第 {index} 步')
            results.append(json.loads(child['answer']))
            rows.extend(child['actual_rows'])
            evidence = child['evidence']
            receipts.append(evidence.get('receipt_ref'))
            if evidence['positive']:
                fields.extend(item for item in evidence['observed_fields'] if item not in fields)
        actual = dict(rows=rows, row_count=len(rows))
        for key, expected in case['assertions'].items():
            if key == 'unique_by':
                if (not rows or any(not isinstance(row, dict) or any(row.get(field) is None for field in expected) for row in rows)
                        or len({digest([row[field] for field in expected]) for row in rows}) != len(rows)):
                    failures.append(key)
            elif not matches(actual, case['assertions'], key):
                failures.append(key)
        if not all(receipts) or len(set(receipts)) != len(receipts):
            failures.append('步骤回执')
        evidence.update(observed_fields=fields, receipt_ref='ev_' + digest(receipts), positive=bool(rows), steps=receipts)
        return dict(case, status='settled', answer=json.dumps(results, ensure_ascii=False), evidence=evidence,
                    judgement=dict(verdict='fail' if failures else 'pass', reason='未满足：' + '、'.join(failures) if failures else '跨页断言通过'))
    source, snapshot = run['source'], run['snapshot_id']
    ref = source.get('workspace_ref') or dict(workspace_id=run['context_workspace'], ontology_id=run['package_ref']['ontology_id'],
                                             purpose=source['purpose'], target_ref=source['id'], source_revision=source['revision'])
    body = dict(run_id=run['id'], case_id=case['case_id'], attempt=case.get('attempt', 0) + 1, step=case.get('step', 1), snapshot_id=snapshot,
                tool=case['tool'], arguments=case['arguments'])
    output = consumer.call('POST', f'/evaluation-contexts/{snapshot}/mcp-calls', token, ref['workspace_id'],
                           headers=consumer.traffic(), json=body)
    expected = dict(ref, snapshot_id=snapshot, execution_kind='mcp', release_id=run['package_ref']['release_id'],
                    provider_id=source['provider'], effective_digest=source['effective_digest'],
                    adapter_revision=source['target']['adapter_revision'])
    receipt = output.get('receipt', {})
    if run['package_ref'].get('package_digest'):
        expected['package_digest'] = run['package_ref']['package_digest']
    if (not isinstance(receipt, dict) or any(receipt.get(key) != value for key, value in expected.items())
            or not receipt.get('receipt_ref')):
        raise Failure('execution_unverified', '回执与固定目标不一致', 422, 'cases')
    if 'error_code' in case['assertions']:
        code = output.get('error_code') if output.get('is_error') is True else None
        matched = code == case['assertions']['error_code'] and output.get('error_type') in ('tool_input_error', 'unsupported_tool')
        evidence = dict(expected, mapping_used=False, positive=False, observed_fields=[], error_code=code,
                        receipt_ref=receipt['receipt_ref'])
        return dict(case, status='settled', answer=json.dumps({'error_code': code}), evidence=evidence,
                    judgement=dict(verdict='pass' if matched else 'fail', reason='符合预期业务错误' if matched else '业务错误不匹配'))
    if receipt.get('mapping_used') is not True or output.get('is_error') is not False:
        raise Failure('execution_unverified', '工具执行失败或回执与固定目标不一致', 422, 'cases')
    result = output.get('result')
    rows = result if isinstance(result, list) else result.get('items') if isinstance(result, dict) else None
    if isinstance(result, dict) and isinstance(result.get('results'), list):
        rows = [row for group in result['results'] for row in group.get('items', [])]
    actual = dict(mapping_used=True, result=result)
    if isinstance(rows, list):
        actual.update(rows=[row.get('properties', row) if isinstance(row, dict) else row for row in rows], row_count=len(rows))
    failures = [key for key in case['assertions'] if not matches(actual, case['assertions'], key)]
    if output.get('truncated') and case.get('last_step', True):
        failures.append('truncated')
    evidence = dict(expected, mapping_used=True, observed_fields=receipt.get('observed_fields', []),
                    receipt_ref=receipt.get('receipt_ref'), positive=bool(rows))
    return dict(case, status='settled', answer=json.dumps(result, ensure_ascii=False), evidence=evidence,
                **({'actual_rows': actual.get('rows', [])} if case.get('step') else {}),
                judgement=dict(verdict='fail' if failures else 'pass', reason='未满足：' + '、'.join(failures) if failures else '工具断言通过'))


def receipt_target(run):
    source = run['source']
    ref = source.get('workspace_ref') or dict(purpose=source.get('purpose', 'business'), target_ref=source['id'], source_revision=source['revision'])
    return dict(snapshot_id=run['snapshot_id'], execution_kind=run['execution_kind'], release_id=run['package_ref']['release_id'],
                adapter_revision=workspace_sources.adapter_revision(source),
                effective_digest=source['effective_digest'], **{key:ref[key] for key in ('purpose','target_ref','source_revision')})


def qa_receipt_target(run):
    source = run['source']
    return dict(receipt_target(run), provider_id=source.get('provider') or 'nl2sql_http',
                workspace_id=run['context_workspace'], ontology_id=run['package_ref']['ontology_id'])


def verification(run, version):
    source, package = run['source'], run['package_ref']
    def invalid():
        raise Failure('evidence_mismatch', '需要同一目标和映射下完整通过的运行及每个对象的实际字段回执', 422)
    if (source.get('family_id') != version.get('family_id')
            or (version.get('family_id') and source.get('mapping_id') and source['mapping_id'] != version['mapping_id'])
            or run['status'] != 'completed' or not run['cases'] or not run.get('snapshot_id') or not run.get('mapping')
            or version['status'] not in ('tested', 'verified') or version['base_release_id'] != package['release_id']
            or version.get('effective_digest', version['content_digest']) != source['effective_digest']
            or version.get('binding_extension') != source.get('binding_extension') or version['object_digest'] != source['object_digest']
            or version.get('relation_digest') != source.get('relation_digest')
            or 'sha256:' + digest(run['mapping']) != version['content_digest']):
        invalid()
    expected = receipt_target(run)
    if run['execution_kind'] == 'qa':
        required = qa_receipt_target(run)
    else:
        required = dict(expected, **source.get('workspace_ref', {}), provider_id=source['provider'])
        if source.get('direct_runtime'):
            required.update(workspace_id=run['context_workspace'], ontology_id=package['ontology_id'])
        if package.get('package_digest'):
            required['package_digest'] = package['package_digest']
    covered, receipts = set(), []
    objects = run['mapping']['objects']
    for case in run['cases']:
        evidence = case.get('evidence') or {}
        if (case['status'] != 'settled' or case.get('override') or case.get('overrides')
                or case.get('judgement', {}).get('verdict') != 'pass'
                or not evidence.get('receipt_ref')
                or any(evidence.get(key) != value for key, value in required.items())):
            invalid()
        receipts.append(evidence['receipt_ref'])
        if run['execution_kind'] == 'mcp' and 'error_code' in case.get('assertions', {}):
            if evidence.get('error_code') != case['assertions']['error_code'] or evidence.get('positive') is not False:
                invalid()
            continue
        if evidence.get('mapping_used') is not True:
            invalid()
        operations = evidence.get('operations') or []
        for observed in evidence.get('observed_fields', []):
            if not isinstance(observed, dict):
                invalid()
            obj = objects.get(observed.get('object'), {})
            if (not obj or observed.get('resource') != obj['resource'] or not observed.get('source')
                    or obj['fields'].get(observed.get('field'), {}).get('source') != observed['source']):
                invalid()
            if source.get('target', {}).get('mapping_modes') == ['api']:
                rule = (source.get('binding_extension') or {}).get('objects', {}).get(observed['object'], {})
                if not any(isinstance(call, dict) and call.get('resource') == obj['resource'] and call.get('operation_id')
                           and (not rule or call['operation_id'] == rule['operation_id'])
                           and type(call.get('pages')) is int and 1 <= call['pages'] <= 10 and call.get('truncated') is False
                           for call in operations):
                    invalid()
            if evidence.get('positive'):
                covered.add(observed['object'])
    if covered != set(objects) or len(receipts) != len(set(receipts)):
        invalid()
    return dict(expected, run_id=run['id'], content_digest=version['content_digest'], object_digest=source['object_digest'],
                mapping_used=True, covered_objects=sorted(covered), receipt_ref='ev_' + digest(receipts))
