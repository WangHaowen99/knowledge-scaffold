import pytest

from agent_gateway.channel_manager.web.web_http_routes import _envelope_from_res


@pytest.mark.parametrize('method, details, expected, status', [
    ('agent_templates.install', {'pending_connectors': ['demo']}, 'CONNECTORS_REQUIRED', 409),
    ('agent_templates.install', {'pending_connectors': []}, 'INTERNAL_ERROR', 500),
    ('mcp.connect', {'code': 'MCP_NOT_FOUND'}, 'MCP_NOT_FOUND', 404),
    ('mcp.install', {'code': 'MCP_BAD_REQUEST'}, 'MCP_BAD_REQUEST', 400),
    ('mcp.connect', {'code': 'unrecognized'}, 'INTERNAL_ERROR', 500),
    ('other', {'pending_connectors': ['demo']}, 'INTERNAL_ERROR', 500),
])
def test_dependency_error_details(method, details, expected, status):
    frame = {'ok': False, 'payload': details, 'error': 'Synthetic example'}
    body, actual = _envelope_from_res(frame, 'example', rpc_method=method)
    assert actual == status
    assert body['error'] == {'code': expected, 'message': frame['error'], 'details': details}


def test_removed_market_asset_reports_not_found():
    frame = {'ok': False, 'payload': {'code': 'HUB_ASSET_NOT_FOUND'}}
    body, status = _envelope_from_res(frame, 'example', rpc_method='agent_templates.install')
    assert status == 404 and '已下线' in body['error']['message']


def test_unallocated_expert_reports_permission_instead_of_server_error():
    frame = {'ok': False, 'payload': {'error': 'package not allowed: agent_template example'}}
    body, status = _envelope_from_res(frame, 'example', rpc_method='agent_templates.install')
    assert status == 403 and '未分配' in body['error']['message']


def test_mcp_auth_rejected_reports_permission():
    frame = {'ok': False, 'code': 'MCP_AUTH_REJECTED'}
    body, status = _envelope_from_res(frame, 'example', rpc_method='mcp.connect')
    assert (status, body['error']['code']) == (403, 'MCP_AUTH_REJECTED')


def test_permission_error_is_not_reclassified():
    frame = {'ok': False, 'code': 'FORBIDDEN', 'payload': {'pending_connectors': ['demo']}}
    body, status = _envelope_from_res(frame, 'example', rpc_method='agent_templates.install')
    assert (status, body['error']['code']) == (403, 'FORBIDDEN')
