"""独立导入页面的端到端 API 验证；所有规则、方案及项目均为合成数据。"""
import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.main import app
from app.services import auth, pack_data
from app.services.packs import builtin, ui
from tests.artifact_process_policy import child_environment, git_executable
from tests.pack_helpers import make_pack
from app.services.workspace import WorkspaceManager

@pytest.fixture()
def page_env(tmp_path, monkeypatch):
    builtin.clear_cache()
    ui.revoke_all()
    manager = WorkspaceManager(tmp_path / 'data', Path(config.ASSETS_DIR))
    monkeypatch.setattr(config, 'DATA_DIR', manager.data_dir)
    monkeypatch.setattr(deps, 'workspaces', manager)
    monkeypatch.setattr(auth, 'ENABLED', False)
    client = TestClient(app)
    pid = client.post('/api/v1/projects', json={'name': 'project_alpha', 'goal': '合成插件页面验证'}).json()['id']
    before = client.get(f'/api/v1/projects/{pid}/extensions').json()
    assert not any('sample-view' in item['id'] for item in before['pages'])
    stage = make_pack(tmp_path / 'package', 'sample-view', '1.0.0', files={
        'commands/sample-view-run.md': '执行合成页面命令 $ARGUMENTS\n',
        'ui/board/index.html': '<!doctype html><html lang="zh-CN"><title>合成页面</title><body>合成页面</body></html>',
        'ui/note/index.html': '<!doctype html><html lang="zh-CN"><title>合成编辑器页面</title></html>',
    }, contributes={'data': [{'key': 'state'}],
        'editors': [{'id': 'note', 'title': '合成编辑器', 'ui_api': '>=1.1 <2.0'}], 'pages': [{
        'id': 'board', 'entry': 'ui/board/index.html', 'ui_api': '>=1.1 <2.0',
        'capabilities': ['entries.read', 'data', 'commands', 'download'], 'read_kinds': ['rule'],
        'nav': {'title': '合成页面', 'icon': 'layers'},
    }, {'id': 'summary', 'ui': 'note', 'nav': {'title': '合成汇总'}}]})
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
        for path in stage.rglob('*'):
            if path.is_file():
                bundle.write(path, path.relative_to(stage).as_posix())
    uploaded = client.post('/api/v1/me/pack-uploads', files={'file': ('sample-view.zip', archive.getvalue(), 'application/zip')})
    assert uploaded.status_code == 202, uploaded.text
    upload_id = uploaded.json()['id']
    checked = client.get(f'/api/v1/me/pack-uploads/{upload_id}').json()
    assert checked['state'] == 'passed', checked
    installed = client.post(f'/api/v1/me/pack-uploads/{upload_id}/install')
    assert installed.status_code == 200, installed.text
    enabled = client.post(f'/api/v1/projects/{pid}/packs', json={'name': 'sample-view', 'version': '1.0.0'})
    assert enabled.status_code == 201, enabled.text
    definition = next(item for item in client.get(f'/api/v1/projects/{pid}/extensions').json()['pages'] if item.get('pack') == 'sample-view')
    assert definition['id'] == 'pack-sample-view--board' and definition['ui']['entry'] == 'ui/board/index.html'
    session = client.post(f'/api/v1/projects/{pid}/packs/sample-view/ui-sessions', json={'page': 'board'})
    assert session.status_code == 201, session.text
    root = manager.project_root(pid)
    for index in range(1, 5):
        path = root / 'ontology' / 'rule' / f'rule_{index:04}.md'
        path.parent.mkdir(exist_ok=True)
        path.write_text(f'# 规则描述\n合成规则 {index}：验证条目读取。\n', encoding='utf-8')
    yield client, manager, pid, root, session.json()
    builtin.clear_cache()
    ui.revoke_all()


def call(env, method, **params):
    client, _, pid, _, session = env
    return client.post(f'/api/v1/projects/{pid}/packs/sample-view/ui-call',
                       json={'session': session['session'], 'method': method, 'params': params})


def test_page_declarations_coexist_without_sharing_data_session(page_env):
    client, _, pid, _, session = page_env
    extensions = client.get(f'/api/v1/projects/{pid}/extensions').json()
    pages = {item['id']: item for item in extensions['pages']}
    assert pages['pack-sample-view--board']['ui']['entry'] == 'ui/board/index.html'
    assert pages['sample-view:summary']['ui'] == 'note'
    assert pages['sample-view:summary']['page'] == 'summary'
    opened = client.post(f'/api/v1/projects/{pid}/packs/sample-view/ui-sessions', json={'editor': 'note'})
    assert opened.status_code == 201, opened.text
    editor = opened.json()
    assert editor['page'] is None and editor['session'] != session['session']
    assert client.get(editor['url']).status_code == 200
    denied = client.post(f'/api/v1/projects/{pid}/packs/sample-view/ui-call',
                         json={'session': editor['session'], 'method': 'data.get', 'params': {'key': 'state'}})
    assert denied.status_code == 403 and denied.json()['code'] == 'forbidden'
    assert call(page_env, 'data.get', key='state').status_code == 200
    assert client.post(f'/api/v1/projects/{pid}/packs/sample-view/disable', json={}).status_code == 200
    disabled = client.get(f'/api/v1/projects/{pid}/extensions').json()['disabled_pages']
    assert {'pack-sample-view--board', 'sample-view:summary'} <= {item['id'] for item in disabled}


@pytest.mark.parametrize('iframe_mode', [False, True])
def test_builtin_editor_and_static_page_keep_separate_sessions(tmp_path, monkeypatch, iframe_mode):
    from app.services.packs import manifest, registry

    stage = tmp_path / 'synthetic-package'
    for entry in ('ui/note/index.html', 'ui/board/index.html'):
        path = stage / entry
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('<!doctype html><title>Synthetic page</title>', encoding='utf-8')
    declaration = manifest.parse({
        'name': 'sample-view', 'version': '1.0.0', 'kind': 'capability',
        'kernel_api': '>=1.0 <2.0', 'ui_mode': 'iframe' if iframe_mode else 'bundled',
        'contributes': {
            'editors': [{'id': 'note', 'ui_api': '>=1.1 <2.0'}],
            'pages': [{'id': 'board', 'entry': 'ui/board/index.html', 'capabilities': ['data']}],
        },
    })
    view = registry.PackView('sample-view', '1.0.0', declaration, stage, official=True)
    monkeypatch.setattr(ui, '_enabled_view', lambda *args: view)
    ui.revoke_all()
    try:
        page = ui.open_session(None, 'project_alpha', view.name, 'board', user='operator_a', page=True)
        assert ui.resolve(None, page['session'], 'board/index.html')[0].is_file()
        if iframe_mode:
            editor = ui.open_session(None, 'project_alpha', view.name, 'note', user='operator_a')
            assert ui.resolve(None, editor['session'], 'note/index.html')[0].is_file()
            assert editor['session'] != page['session'] and editor['page'] is None
            with pytest.raises(ui.PackUiError) as denied:
                ui.page_session(None, 'project_alpha', view.name, editor['session'], 'operator_a')
            assert denied.value.code == 'forbidden'
        else:
            with pytest.raises(ui.PackUiError) as bundled:
                ui.open_session(None, 'project_alpha', view.name, 'note', user='operator_a')
            assert bundled.value.details == {'mode': 'bundled'}
    finally:
        ui.revoke_all()


def test_import_static_page_data_and_zip(page_env):
    client, manager, pid, root, session = page_env
    static = client.get(session['url'])
    assert static.status_code == 200 and 'sandbox allow-scripts' in static.headers['content-security-policy']
    entries = call(page_env, 'entries.list').json()
    assert len(entries['items']) == 4 and 'next_cursor' not in entries
    studio_rows = {row['key']: row for row in client.get(f'/api/v1/projects/{pid}/studio/entries').json()['items']}
    assert all(item['updated_at'] == studio_rows[item['key']]['updated_at'] for item in entries['items'])
    before = subprocess.check_output([git_executable(), 'rev-parse', 'HEAD'], cwd=root, shell=False, timeout=60, env=child_environment(root))
    value = {'items': ['synthetic']}
    saved = call(page_env, 'data.save', key='state', revision=0, value=value)
    assert saved.status_code == 200, saved.text
    value['items'].append('updated')
    assert call(page_env, 'data.save', key='state', revision=1, value=value).status_code == 200
    assert call(page_env, 'data.get', key='state').json()['value'] == value
    assert (root / pack_data.data_rel('sample-view', 'state')).is_file()
    assert subprocess.check_output([git_executable(), 'rev-parse', 'HEAD'], cwd=root, shell=False, timeout=60, env=child_environment(root)) == before
    downloaded = call(page_env, 'files.download', name='rules.zip', items=[
        {'kind': 'rule', 'key': 'rule_0001', 'as': 'alpha/beta/rule_0001.md'},
        {'kind': 'rule', 'key': 'rule_0002', 'as': 'alpha/beta/rule_0002.md'},
    ])
    assert downloaded.status_code == 200, downloaded.text
    zipped = zipfile.ZipFile(io.BytesIO(downloaded.content))
    assert zipped.namelist() == ['alpha/beta/rule_0001.md', 'alpha/beta/rule_0002.md']
    assert call(page_env, 'entries.get', kind='object', key='rule_0001').status_code == 404
    assert call(page_env, 'files.download', items=[{'kind': 'rule', 'key': '../.git/config'}]).status_code == 403
    assert call(page_env, 'data.get', key='unknown').status_code == 404
    assert call(page_env, 'arbitrary.request').status_code == 403
    assert client.post(f'/api/v1/projects/{pid}/packs/sample-view/disable', json={}).status_code == 200
    assert call(page_env, 'entries.list').status_code == 409
    assert client.get(session['url']).status_code == 404


def test_proposal_confirmation_and_stale_entry_snapshot(page_env):
    _, _, _, root, _ = page_env
    def propose():
        data = call(page_env, 'data.get', key='state').json()
        path = root / pack_data.proposal_rel('sample-view', 'state')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'base_revision': data['revision'], 'value': {'items': ['synthetic']},
            'snapshot': {'kinds': ['rule'], 'revision': call(page_env, 'entries.list').json()['snapshot']}}), encoding='utf-8')
        return call(page_env, 'data.get', key='state').json()
    data = propose()
    assert data['value'] is None and data['proposal']['value'] == {'items': ['synthetic']}
    assert call(page_env, 'data.apply', key='state', revision=0, proposal_id='other').status_code == 409
    (root / 'ontology/rule/rule_0001.md').write_text('# 规则描述\n合成规则内容变化\n', encoding='utf-8')
    assert call(page_env, 'data.apply', key='state', revision=0, proposal_id=data['proposal']['id']).status_code == 409
    assert call(page_env, 'data.discard', key='state').json()['value'] is None
    data = propose()
    result = call(page_env, 'data.apply', key='state', revision=0, proposal_id=data['proposal']['id'])
    assert result.status_code == 200 and result.json()['value'] == data['proposal']['value']
    assert result.json()['proposal'] is None


def test_command_dispatch_uses_page_identity_and_synced_data(page_env, monkeypatch):
    from app.routers import sessions
    from fastapi.responses import JSONResponse
    from app.kernel.changesets import service as changesets
    _, _, _, root, _ = page_env
    value = {'items': ['synthetic']}
    call(page_env, 'data.save', key='state', revision=0, value=value)
    async def dispatch(pid, project_root, request, body):
        assert body['origin']['page'] == 'pack-sample-view--board'
        assert body['command'] == '/sample-view-run' and body['args'] == {'mode': 'all'}
        copied = changesets.existing_copy(project_root)
        assert copied and json.loads((copied / pack_data.data_rel('sample-view', 'state')).read_text())['value'] == value
        return JSONResponse({'task': {'state': 'queued'}})
    monkeypatch.setattr(sessions, 'dispatch_command', dispatch)
    response = call(page_env, 'commands.run', command='/sample-view-run', args={'mode': 'all'})
    assert response.status_code == 200, response.text
