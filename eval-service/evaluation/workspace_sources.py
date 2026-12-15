"""Consumer-owned connections: resolve references without copying configuration."""
import re
from urllib.parse import quote

from .core import Failure


REFERENCE_KEYS = {'workspace_id', 'ontology_id', 'purpose', 'target_ref', 'source_revision'}
TARGET_KEYS = {'purpose', 'target_ref', 'source_revision', 'provider_id', 'adapter_revision',
               'mapping_modes', 'mapping_requirement', 'execution_kinds', 'scope_label',
               'capabilities', 'discovery', 'trial'}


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


def resolve(consumer, token, ref):
    if (not isinstance(ref, dict) or set(ref) != REFERENCE_KEYS
            or not ref['workspace_id'] or not ref['ontology_id']
            or ref['purpose'] not in ('business', 'search')
            or not isinstance(ref['target_ref'], str) or not 0 < len(ref['target_ref']) <= 256
            or type(ref['source_revision']) is not int or ref['source_revision'] < 1):
        raise Failure('reference_invalid', '请选择有效的数据源引用', 422)
    targets = options(consumer, token, ref['workspace_id'], ref['ontology_id'])
    for target in targets:
        if all(target.get(key) == ref[key] for key in ('purpose', 'target_ref', 'source_revision')):
            return target
    raise Failure('target_changed', '来源配置或用途已变化，请重新选择', 409)


def definition(consumer, token, body):
    if set(body) - {'name', 'mode', 'workspace_ref', 'revision'}:
        raise Failure('definition_invalid', '工作空间引用不接受连接参数或指定提供方', 422)
    ref = body.get('workspace_ref')
    target = resolve(consumer, token, ref)
    return dict(name=body['name'], mode='workspace', workspace_ref=ref,
                provider=target['provider_id'], target=target)
