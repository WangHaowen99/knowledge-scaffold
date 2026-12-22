"""Consumer-owned connections: resolve references without copying configuration."""
import re
from urllib.parse import quote

from .core import Failure


REFERENCE_KEYS = {'workspace_id', 'ontology_id', 'purpose', 'target_ref', 'source_revision'}
DIRECT = {'postgres', 'api_gateway', 'dataagent', 'hugegraph', 'mindsdb'}
SECRET_FIELDS = {'password', 'token'}
TARGET_KEYS = {'purpose', 'target_ref', 'source_revision', 'provider_id', 'adapter_revision',
               'mapping_modes', 'mapping_requirement', 'execution_kinds', 'scope_label',
               'capabilities', 'discovery', 'trial'}


def direct_request(consumer, token, provider, purpose, config, action, **kwargs):
    try:
        return consumer.call('POST', '/evaluation-connections', token, headers=consumer.traffic(),
                             json=dict(provider=provider, purpose=purpose, config=config, action=action, **kwargs))
    except Failure as error:
        if error.code == 'graph_empty' or (error.upstream_status or error.status) != 422:
            raise
        message = {'validate': '请检查连接参数', 'test': '连接测试失败，请检查地址、凭据和网络',
                   'schema': '无法读取数据源结构', 'trial': '只读试查失败，请检查字段和访问权限'}[action]
        raise Failure('direct_' + action + '_failed', message, 422) from error


def direct_config(store, provider, purpose, config, existing):
    if not isinstance(config, dict) or not config or len(config) > 64:
        raise Failure('connection_invalid', '连接参数格式错误', 422)
    if any(type(value) not in (str, int, bool, float) or len(str(value)) > 4096 for value in config.values()):
        raise Failure('connection_invalid', '连接参数格式错误', 422)
    result = dict(config)
    if existing and existing.get('provider') == provider and existing.get('connection'):
        previous = store.decrypt(existing['connection'])
        for key in SECRET_FIELDS:
            if previous.get(key) and not result.get(key):
                if (existing.get('purpose') != purpose or any(previous.get(field) != result.get(field)
                        for field in ('url', 'uri', 'host', 'port', 'username', 'login'))):
                    raise Failure('secret_required', '连接目标已变更，请重新填写凭据', 422)
                result[key] = previous[key]
    return result


def adapter_revision(source):
    provider = source.get('provider') or 'nl2sql_http'
    return source.get('target', {}).get('adapter_revision', provider + '_1')


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise Failure('reference_invalid', '工作空间或知识包标识无效', 422)
    return value


def options(consumer, token, workspace_id='', ontology_id=''):
    if not workspace_id:
        if ontology_id:
            raise Failure('workspace_required', '请选择来源工作空间', 422)
        response = consumer.call('GET', '/workspaces', token)
        return [{'id': item['id'], 'name': item['name']} for item in response.get('workspaces', [])
                if item.get('can_administer', item.get('role') == 'admin') is True and item.get('purpose') != 'evaluation']
    workspace_id = identifier(workspace_id)
    if not ontology_id:
        response = consumer.call('GET', '/ontologies', token, workspace_id)
        return [{'id': item['id'], 'name': item['name']} for item in response.get('ontologies', [])
                if item.get('enabled')]
    path = f'/ontologies/{quote(identifier(ontology_id), safe="")}/evaluation-targets'
    response = consumer.call('GET', path, token, workspace_id)
    return [{key: item[key] for key in TARGET_KEYS if key in item} for item in response.get('items', [])]


def connections(consumer, token):
    items = []
    incomplete = False
    for space in options(consumer, token):
        try:
            packages = options(consumer, token, space['id'])
        except Failure as error:
            if error.status == 401:
                raise
            incomplete = True
            continue
        for package in packages:
            try:
                targets = options(consumer, token, space['id'], package['id'])
            except Failure as error:
                if error.status == 401:
                    raise
                incomplete = True
                continue
            for target in targets:
                items.append(dict(workspace_id=space['id'], workspace_name=space['name'],
                                  ontology_id=package['id'], connection_name=package['name'], **target))
    return dict(items=items, incomplete=incomplete)


def resolve(consumer, token, ref):
    if not isinstance(ref, dict) or set(ref) != REFERENCE_KEYS:
        raise Failure('reference_invalid', '请选择有效的数据源引用', 422)
    if not ref['workspace_id'] or not ref['ontology_id'] or ref['purpose'] not in ('business', 'search'):
        raise Failure('reference_invalid', '请选择有效的数据源引用', 422)
    if not isinstance(ref['target_ref'], str) or not 0 < len(ref['target_ref']) <= 256:
        raise Failure('reference_invalid', '请选择有效的数据源引用', 422)
    if type(ref['source_revision']) is not int or ref['source_revision'] < 1:
        raise Failure('reference_invalid', '请选择有效的数据源引用', 422)
    targets = options(consumer, token, ref['workspace_id'], ref['ontology_id'])
    for target in targets:
        if all(target.get(key) == ref[key] for key in ('purpose', 'target_ref', 'source_revision')):
            return target
    raise Failure('target_changed', '来源配置或用途已变化，请重新选择', 409)


def graph_scope(consumer, token, ref):
    target = resolve(consumer, token, ref)
    if target.get('provider_id') not in ('neo4j', 'hugegraph'):
        raise Failure('scope_unsupported', '此连接没有图数据隔离配置', 422)
    response = consumer.call('GET', f"/ontologies/{ref['ontology_id']}/data-source", token, ref['workspace_id'])
    if (response.get('source_revision') != ref['source_revision'] or response.get('effective_purpose') != ref['purpose']
            or response.get('ontology_id') != ref['ontology_id']):
        raise Failure('target_changed', '来源配置或用途已变化，请重新选择', 409)
    slot = response.get('source') or {}
    if ref['purpose'] == 'search':
        slot = slot.get('search') or {}
    scope = slot.get('effective_scope') or {}
    if scope.get('valid') is not True:
        raise Failure('scope_required', '请在来源工作空间检查图数据隔离配置', 422)
    return {f'{part}_{key}': scope[part][key] for part in ('workspace', 'ontology') for key in ('property', 'value')}


def definition(consumer, token, body):
    if set(body) - {'name', 'mode', 'workspace_ref', 'revision'}:
        raise Failure('definition_invalid', '工作空间引用不接受连接参数或指定提供方', 422)
    ref = body.get('workspace_ref')
    target = resolve(consumer, token, ref)
    return dict(name=body['name'], mode='workspace', workspace_ref=ref,
                provider=target['provider_id'], target=target)
