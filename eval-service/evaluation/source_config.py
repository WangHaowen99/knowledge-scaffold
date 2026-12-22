"""Safe connection forms and bounded connectivity checks."""
import re
import time
from urllib.parse import urlsplit

from .core import Failure, endpoint
from .data_sources import identifier
from .workspace_sources import SECRET_FIELDS

SQL_KEYS = ('url', 'scene', 'evaluation_workspace_id', 'token')
GRAPH_SCOPE_KEYS = ('workspace_property', 'workspace_value', 'ontology_property', 'ontology_value')
GRAPH_KEYS = ('uri', 'database', 'username', 'password', *GRAPH_SCOPE_KEYS)
GRAPH_SCHEMES = ('bolt', 'neo4j', 'bolt+s', 'neo4j+s', 'bolt+ssc', 'neo4j+ssc')
SQL_SCOPE_KEYS = ('evaluation_workspace_id',)
SCOPE_VALUE = re.compile(r'[a-z][a-z0-9_-]{0,63}')


def ontology_filter(config, ontology_id, importing=False):
    if not config.get('ontology_property'):
        return ''
    return ontology_id if importing else config.get('ontology_value') or ontology_id


def validate_graph_scope(config, importing=False):
    for key in GRAPH_SCOPE_KEYS:
        value = config.get(key, '')
        if not isinstance(value, str) or len(value) > 256 or any(ord(char) < 32 for char in value):
            raise Failure('connection_invalid', '隔离字段和值应为不超过 256 字符的单行文本', 422)
    if 'workspace_property' in config and not config['workspace_property'].strip():
        raise Failure('scope_required', '请填写 Workspace 隔离字段', 422)
    workspace = identifier(config.get('workspace_property', 'd2o_workspace_id'))
    ontology = config.get('ontology_property')
    if ontology and identifier(ontology) == workspace:
        raise Failure('connection_invalid', 'Workspace 与 Ontology 隔离字段不能相同', 422)
    if importing:
        if not ontology or config.get('ontology_value'):
            raise Failure('graph_scope_required', '图导入必须填写 Ontology 隔离字段，隔离值由当前知识包指定', 422)
        if config.get('workspace_value') and not SCOPE_VALUE.fullmatch(config['workspace_value']):
            raise Failure('workspace_invalid', '请选择有效的导入工作空间', 422)
    if not ontology and config.get('ontology_value'):
        raise Failure('connection_invalid', '设置 Ontology 隔离值前请先填写隔离字段', 422)


def check_import_workspace(consumer, token, config):
    validate_graph_scope(config, importing=True)
    if not config.get('workspace_value'):
        raise Failure('scope_required', '请先选择导入工作空间', 422)
    consumer.validate_workspace(token, config['workspace_value'])


def graph_read_filter(config, ontology_id):
    validate_graph_scope(config)
    if not config.get('workspace_value', '').strip():
        raise Failure('scope_required', '请到「配置 → 数据源」填写 Workspace 隔离值并保存。', 422)
    workspace = config.get('workspace_property', 'd2o_workspace_id')
    predicate = f'node.`{workspace}` = $workspace'
    params = {'workspace': config['workspace_value']}
    if config.get('ontology_property'):
        predicate += f" AND node.`{config['ontology_property']}` = $ontology"
        params['ontology'] = ontology_filter(config, ontology_id)
        if not params['ontology']:
            raise Failure('scope_required', '请先选择知识包或填写 Ontology 隔离值', 422)
    return predicate, params


def check_graph_access(consumer, token, config, importing=False):
    if importing:
        check_import_workspace(consumer, token, config)
        return
    validate_graph_scope(config)
    value = config.get('workspace_value', '').strip()
    if not value:
        raise Failure('scope_required', '请填写 Workspace 隔离值', 422)
    if (config.get('workspace_property') or 'd2o_workspace_id').strip() != 'd2o_workspace_id' or not SCOPE_VALUE.fullmatch(value):
        return
    try:
        workspace = consumer.call('GET', f'/workspaces/{value}', token)
    except Failure as error:
        if error.upstream_status == 404:
            return
        if error.upstream_status != 403:
            raise
        workspace = {}
    if workspace.get('id') != value or workspace.get('purpose') == 'evaluation':
        raise Failure('graph_scope_forbidden', '当前账号无权使用此图数据范围，请填写已授权的隔离值', 403)


def scope_missing(provider, connection):
    """Why the connection cannot be evaluated yet, or '' when its isolation scope is filled in."""
    key = 'workspace_value' if provider in ('neo4j', 'hugegraph') else 'evaluation_workspace_id'
    return '' if str(connection.get(key) or '').strip() else '请先编辑数据源，补全数据隔离配置并保存。'


class SourceConfig:
    def __init__(self, store, http):
        self.store, self.http = store, http

    def connection(self, owner, provider, raw=None, existing=None):
        previous = {}
        if existing and existing.get('provider') == provider and existing.get('connection'):
            previous = self.store.decrypt(existing['connection'])
        if raw is None:
            if not previous:
                raise Failure('connection_missing', '请填写连接配置', 422)
            raw = previous
        if not isinstance(raw, dict):
            raise Failure('connection_invalid', '连接配置需要对象', 422)
        keys = GRAPH_KEYS if provider == 'neo4j' else SQL_KEYS
        if set(raw) - set(keys):
            raise Failure('connection_invalid', '连接配置包含不支持的字段', 422)
        if any(not isinstance(v,str) for v in raw.values()):
            raise Failure('connection_invalid','连接字段需要文本值',422)
        value = {key: str(raw.get(key, '')).strip() for key in keys}
        if any(len(v) > 4096 for v in value.values()):
            raise Failure('connection_invalid', '连接字段超过长度限制', 422)
        if provider!='neo4j':
            value['url']=endpoint(value['url'])
            if value['url'].endswith('/api/v1'): value['url']=value['url'][:-7]
        secret = 'password' if provider == 'neo4j' else 'token'
        target_keys = ('uri', 'username') if provider == 'neo4j' else ('url',)
        if not value[secret] and previous:
            if any(value[k] != previous.get(k, '') for k in target_keys):
                raise Failure('secret_required', '连接地址或账号已变化，请重新填写访问凭据', 422)
            value[secret] = previous.get(secret, '')
        if provider == 'neo4j':
            uri = urlsplit(value['uri'])
            extras = (uri.username, uri.password, uri.query, uri.fragment)
            if uri.scheme not in GRAPH_SCHEMES or not uri.hostname or any(extras):
                raise Failure('connection_invalid', '请填写有效的 Neo4j URL', 422)
            if not value['username'] or not value['password']:
                raise Failure('connection_invalid', '请填写图库账号与密码', 422)
            value['database'] = identifier(value['database'] or 'neo4j')
            if not value['workspace_property']:
                value['workspace_property'] = 'd2o_workspace_id'
            validate_graph_scope(value)
        else:
            if not re.fullmatch(r'[A-Za-z0-9_]{1,60}', value['scene']):
                raise Failure('connection_invalid', 'Scene 须为 1-60 个英文字母、数字或下划线', 422)
            if value['evaluation_workspace_id'] and not SCOPE_VALUE.fullmatch(value['evaluation_workspace_id']):
                raise Failure('connection_invalid', '工作空间绑定无效，请重新选择', 422)
        return value

    def scope(self, owner, record, values):
        """The record's connection with only its isolation scope replaced; secrets and the rest stay as saved."""
        provider = record.get('provider')
        keys = GRAPH_SCOPE_KEYS if provider == 'neo4j' else SQL_SCOPE_KEYS
        if any(value is not None for key, value in values.items() if key not in keys):
            raise Failure('connection_invalid', '隔离范围包含该数据源不支持的字段', 422)
        current = self.store.decrypt(record['connection'])
        value = self.connection(owner, provider, {**current, **{k: values[k] for k in keys if values.get(k) is not None}}, record)
        missing = scope_missing(provider, value)
        if missing:
            raise Failure('scope_required', missing, 422)
        if provider == 'neo4j':
            validate_graph_scope(value, record.get('import_data'))
        return value

    def scope_summary(self, source):
        if source.get('mode') != 'connection' or not source.get('connection'):
            return {'workspace_id': ''}
        connection = self.store.decrypt(source['connection'])
        if source.get('provider') in ('neo4j', 'hugegraph'):
            return {'workspace_id': connection.get('workspace_value', ''),
                    'graph_scope': {key: connection.get(key, 'd2o_workspace_id' if key == 'workspace_property' else '')
                                    for key in GRAPH_SCOPE_KEYS}}
        return {'workspace_id': connection.get('evaluation_workspace_id', '')}

    def require_scope(self, source):
        """Check the isolation scope stored with the connection."""
        if source.get('mode') != 'connection' or not source.get('connection'):
            return
        missing = scope_missing(source.get('provider'), self.store.decrypt(source['connection']))
        if missing:
            raise Failure('scope_required', missing, 422)

    def view(self, owner, record):
        value = {k: v for k, v in record.items() if k != 'connection'}
        if record.get('connection'):
            config = self.store.decrypt(record['connection'])
            if record.get('direct_runtime'):
                value['connection_view'] = {key: item for key, item in config.items() if key not in SECRET_FIELDS}
                value['configured_secrets'] = [key for key in SECRET_FIELDS if config.get(key)]
                value['inputs'] = []
                return value
            secret = 'password' if record.get('provider') == 'neo4j' else 'token'
            allowed = GRAPH_KEYS if secret == 'password' else SQL_KEYS
            value['connection_view'] = {k: config[k] for k in allowed if k != secret and k in config}
            value['secret_configured'] = bool(config.get(secret))
        value['inputs'] = []
        for fid in record.get('input_ids', []):
            try:
                item = self.store.get(owner, fid, 'inputs')
            except Failure as exc:
                if exc.status!=404: raise
                item = None
            if item:
                value['inputs'].append({k: item[k] for k in ('id', 'name', 'size', 'tables')})
        return value

    def test_connection(self, provider, connection):
        if provider not in ('nl2sql_http', 'nl2sql_template'):
            raise Failure('provider_invalid', '仅 NL2SQL 连接支持此连接测试', 422)
        try:
            response = self.http.json(
                'POST', connection['url'], '/api/v1/sql', token=connection.get('token', ''),
                json={'scene': connection['scene'], 'sql': 'SELECT 1'}, timeout=10, limit=64*1024)
        except Failure as exc:
            raise Failure('connection_unavailable', '连接测试失败，请检查服务地址、Scene、凭据与网络',
                          503, 'connection_test') from exc
        if not isinstance(response, dict) or response.get('success') is not True:
            raise Failure('connection_test_failed', '数据服务未通过连接测试，请检查 Scene 与访问权限',
                          422, 'connection_test')
        return {'success': True, 'message': '连接测试通过', 'tested_at': time.time()}
