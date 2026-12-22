"""Freeze Mapping inputs and verify the receipts of business QA runs."""
import time
import uuid

from . import workspace_sources
from .core import Failure, digest
from .mapping_extension import effective_digest
from .source_config import check_graph_access, ontology_filter


def freeze(store, owner, body, source, base, packages, token, raw):
    from .mapping_drafts import definitions, definition_hashes
    target = source['target']
    unsupported = body.execution_kind not in target['execution_kinds'] or body.workspace_id
    if unsupported or base['kind'] != 'release' or source['workspace_ref']['purpose'] != 'business':
        raise Failure('capability_missing', '运行方式与生效目标不一致', 422)
    if body.mapping_id:
        if body.draft_id or body.draft_revision is not None:
            raise Failure('invalid_mapping', '只能指定一个映射版本', 422)
        path = f"/api/packages/{base['ontology_id']}/mappings/{workspace_sources.identifier(body.mapping_id)}"
        version = packages.call('GET', path, token)
        if version['status'] not in ('tested', 'verified') or version['mode'] not in target['mapping_modes']:
            raise Failure('mapping_required', '请重新选择已发布且支持当前数据源的 Mapping。', 409)
        if version.get('family_id') and (version['base_release_id'] != base['release_id']
                or version['base_digest'].removeprefix('sha256:') != base['package_digest']):
            raise Failure('mapping_required', 'Mapping 与所选知识包版本不一致，请到「配置 → Mapping 管理」为该版本发布映射。', 409)
        objects = definitions(raw)
        mapping = packages.call('GET', f"{path}/content", token)
        if version['content_digest'] != 'sha256:' + digest(mapping):
            raise Failure('content_corrupt', '映射校验失败', 409)
        if any(version.get(key) != value for key, value in definition_hashes(objects).items()):
            changed = []
            for name, obj in mapping['objects'].items():
                if name not in objects or set(obj['fields']) - set(objects[name]['fields']):
                    changed.append(name)
            detail = '涉及对象：' + '、'.join(changed[:20]) + '。' if changed else ''
            raise Failure('mapping_required', '知识包对象或关系已变化。' + detail + '请到「配置 → Mapping 管理」核对后重新发布。', 409)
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
                or draft['data_source_revision'] != reference['revision']):
        raise Failure('check_expired', '草稿、包或数据源发生变化，请重新试查', 409)
    if trial['state'] != 'passed' or (draft.get('family_id') and draft['mode'] not in target['mapping_modes']):
        raise Failure('check_expired', '草稿、包或数据源发生变化，请重新试查', 409)
    if time.time() - trial['checked_at'] > 600 or draft['content_digest'] != trial['content_digest']:
        raise Failure('check_expired', '草稿、包或数据源发生变化，请重新试查', 409)
    if any(draft['package_ref'][key] != base[key] for key in ('ontology_id', 'release_id', 'package_digest')):
        raise Failure('check_expired', '草稿、包或数据源发生变化，请重新试查', 409)
    return dict(source, check_id=trial['check_id'], effective_digest=draft.get('effective_digest', draft['content_digest']),
                **{key: draft[key] for key in ('family_id', 'family_name') if key in draft},
                binding_extension=draft.get('binding_extension'), relation_digest=draft.get('relation_digest'),
                object_digest=draft['object_digest'], draft_id=draft['id'], draft_revision=draft['revision']), draft['mapping']


def empty_import_fields(store, source, run):
    from .graph_import import GraphImports, graph_scope, nullable_empty_fields
    connection = GraphImports.connection(store, source, run['package_ref']['ontology_id'])
    rows = GraphImports.converted_rows(store.decrypt(source['tables_snapshot']), run['mapping'],
                                       run.get('relations') or {}, graph_scope(connection))
    return nullable_empty_fields(run['mapping'], rows)


def prepare(engine, owner, run, token):
    if run.get('execution_kind') != 'qa':
        raise Failure('execution_mismatch', '请重新准备问答评测', 422)
    source = run['source']
    if engine.store.get(owner, source['id'], 'data-sources')['revision'] != source['revision']:
        raise Failure('target_changed', '评测数据源定义已改变', 409)
    ref = source.get('workspace_ref')
    if ref:
        workspace_sources.resolve(engine.consumer, token, ref)
    elif source.get('provider') in ('neo4j', 'hugegraph'):
        check_graph_access(engine.consumer, token, engine.store.decrypt(source['connection']), source.get('import_data'))
    raw, release = engine.packages.fetch(run['package_ref'], token)
    if source.get('mapping_id'):
        path = f"/api/packages/{release['ontology_id']}/mappings/{source['mapping_id']}"
        version = engine.packages.call('GET', path, token)
        if version['status'] not in ('tested', 'verified') or version.get('effective_digest', version['content_digest']) != source['effective_digest']:
            raise Failure('mapping_unavailable', '指定的映射已不可用', 409)
    private = engine.consumer.ensure(token, run['id'])
    if run.get('judge') and run['judge'] != engine.judge.profile_for_run(run['judge'], owner=owner):
        raise Failure('configuration_changed', 'Judge 配置已变化', 409)
    profile = engine.consumer.profile(token, private, run.get('model_profile_id', ''))
    if run.get('model') and profile != run['model']:
        raise Failure('configuration_changed', '问答模型配置已变化', 409)
    engine.consumer.install(token, private, raw, release)
    engine.update(owner, run['id'], model=profile, installed=True, workspace=private, managed_workspace=True)
    local = None
    empty_fields = {}
    if not ref:
        if source.get('provider') == 'neo4j' and source.get('import_data'):
            empty_fields = empty_import_fields(engine.store, source, run)
        if source.get('provider') in ('neo4j', 'hugegraph'):
            config = engine.store.decrypt(source['connection'])
            if config.get('ontology_property'):
                config['ontology_value'] = ontology_filter(config, release['ontology_id'], source.get('import_data'))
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
    if empty_fields:
        body['empty_import_fields'] = empty_fields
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
    if source.get('family_id') != version.get('family_id'):
        invalid()
    if version.get('family_id') and source.get('mapping_id') and source['mapping_id'] != version['mapping_id']:
        invalid()
    if run['status'] != 'completed' or not run['cases'] or not run.get('snapshot_id'):
        invalid()
    if (not run.get('mapping') or version['status'] not in ('tested', 'verified')
                or version['base_release_id'] != package['release_id']):
        invalid()
    if version.get('effective_digest', version['content_digest']) != source['effective_digest']:
        invalid()
    if (version.get('binding_extension') != source.get('binding_extension')
                or version['object_digest'] != source['object_digest']
                or version.get('relation_digest') != source.get('relation_digest')):
        invalid()
    if 'sha256:' + digest(run['mapping']) != version['content_digest']:
        invalid()
    expected = receipt_target(run)
    if run['execution_kind'] != 'qa':
        invalid()
    required = qa_receipt_target(run)
    covered, receipts = set(), []
    objects = run['mapping']['objects']
    for case in run['cases']:
        evidence = case.get('evidence') or {}
        if case['status'] != 'settled' or case.get('override') or case.get('overrides'):
            invalid()
        if (case.get('judgement', {}).get('verdict') != 'pass' or not evidence.get('receipt_ref')
                        or any(evidence.get(key) != value for key, value in required.items())):
            invalid()
        receipts.append(evidence['receipt_ref'])
        if evidence.get('mapping_used') is not True:
            invalid()
        operations = evidence.get('operations') or []
        for observed in evidence.get('observed_fields', []):
            if not isinstance(observed, dict):
                invalid()
            obj = objects.get(observed.get('object'), {})
            if not obj or observed.get('resource') != obj['resource'] or not observed.get('source'):
                invalid()
            if obj['fields'].get(observed.get('field'), {}).get('source') != observed['source']:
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
