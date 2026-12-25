"""Unit tests for shared online/offline setup wizard and --config deployment."""

from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

COMPOSE_ROOT = Path(__file__).resolve().parents[1]
ENTERPRISE = COMPOSE_ROOT / 'swarm/enterprise'
OFFLINE_DIR = COMPOSE_ROOT.parent / 'ks-offline'
with patch.object(sys, 'path', [str(ENTERPRISE), *sys.path]):
    import employee
    import first_install
    import setup_wizard

ENV_KEYS = (
    'KBS_PUBLIC_HOST', 'KBS_WEB_BIND', 'KBS_AUTH_MODE', 'KBS_KNOWLEDGE_AUTHZ',
    'KBS_KNOWLEDGE_BACKENDS', 'IDENTITY_FEDERATION_ONLY', 'KBS_USER_PORT',
    'KBS_MANAGER_PORT', 'KBS_SKILLHUB_PORT', 'KBS_DEMO_IDP_PORT',
    'KBGW_PORT', 'LF_ENGINE_PORT', 'DA_ENGINE_PORT', 'KBS_CONNECTIONS_PATH',
    'KBS_DEPLOY_CONFIG', 'KBS_RECONFIGURE', 'KBS_LLM_BASE_URL', 'KBS_LLM_API_KEY',
    'DA_KB_CHAT_MODEL', 'DA_KB_EMBED_MODEL', 'DA_MODEL_NAME', 'LF_MODEL_NAME',
    'WEKNORA_CHAT_MODEL', 'WEKNORA_EMBED_MODEL', 'WEKNORA_EMBED_DIM',
    'KBS_PRIVATE_SKILLHUB', 'KBS_START_TIMEOUT', 'WORK_ORIGIN',
    'KBS_ENTERPRISE_PROJECT', 'KBS_PROJECT',
)


def _clear_env(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _valid_oauth2_config(work_origin='http://workswarm.example.org:16199'):  # NOSONAR(S5332) Synthetic test URL.
    return {
        'connections': [{
            'provider_type': 'oauth2_userinfo',
            'connection_id': 'staff',
            'name': '员工统一认证',
            'issuer': 'https://sso.example.org/saaslogin1/oauth2',
            'organization_id': 'org_staff',
            'client_id': 'synthetic-client',
            'client_secret': secrets.token_urlsafe(24),
            'redirect_uri': f'{work_origin}/idp/v1/auth/federation/staff/callback',
            'authorization_endpoint': 'https://sso.example.org/saaslogin1/oauth2/authorize',
            'token_endpoint': 'https://sso.example.org/saaslogin1/oauth2/accesstoken',
            'userinfo_endpoint': 'https://sso.example.org/saaslogin1/oauth2/userinfo',
            'scope': 'base.profile',
            'display': 'page',
            'userinfo_auth': 'query',
            'pkce': False,
            'handoff_access_token': False,
            'subject_field': 'uuid',
            'subject_prefix': 'uuid~',
            'user_id_strategy': 'external_subject',
            'name_fields': ['displayName', 'cn'],
        }]
    }


def _manifest(backends=('dap', 'weknora'), default_auth='oauth2-demo'):
    return {'backends': list(backends), 'default_auth_mode': default_auth}


def test_online_interactive_defaults_and_advanced_ports(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    answers = ['', '', '', '', '', '', '', 'y', '5295', '5296', '5297']
    monkeypatch.setattr('builtins.input', Mock(side_effect=answers))
    state = tmp_path / 'state'
    assert setup_wizard.configure_online(state) is True
    saved = first_install.values(state / 'deploy.env')
    assert saved['KBS_PUBLIC_HOST'] == '127.0.0.1'
    assert saved['KBS_WEB_BIND'] == '127.0.0.1'
    assert saved['KBS_AUTH_MODE'] == 'local'
    assert saved['KBS_KNOWLEDGE_AUTHZ'] == 'on'
    assert saved['KBS_KNOWLEDGE_BACKENDS'] == 'dap,weknora'
    assert saved['KBS_USER_PORT'] == '15199'
    assert saved['KBGW_PORT'] == '5295'
    assert saved['LF_ENGINE_PORT'] == '5296'
    assert saved['DA_ENGINE_PORT'] == '5297'
    assert not (state / 'secrets.env').exists()


def test_online_interactive_oauth2_imports_connections_or_runs_wizard(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    conn_dir = tmp_path / 'conn'
    conn_dir.mkdir()
    work_origin = 'http://workswarm.example.org:16199'  # NOSONAR(S5332) Synthetic test workbench origin.
    (conn_dir / 'connections.json').write_text(json.dumps(_valid_oauth2_config(work_origin)), encoding='utf-8')
    answers = ['workswarm.example.org', '2', '1', 'dap', '16199', '16200', '9102', 'n', str(conn_dir)]
    monkeypatch.setattr('builtins.input', Mock(side_effect=answers))
    state = tmp_path / 'state-import'
    setup_wizard.configure_online(state)
    saved = first_install.values(state / 'deploy.env')
    assert saved['KBS_AUTH_MODE'] == 'oauth2'
    assert saved['KBS_KNOWLEDGE_BACKENDS'] == 'dap'
    assert saved['WORK_ORIGIN'] == work_origin
    copied = state / 'federation/connections.json'
    assert copied.is_file()
    if os.name != 'nt':
        assert copied.stat().st_mode & 0o777 == 0o600

    # Blank path delegates to employee._wizard
    _clear_env(monkeypatch)
    captured = {}

    def fake_wizard(target_state):
        captured['state'] = target_state
        captured['origin'] = os.environ.get('WORK_ORIGIN')
        (target_state / 'federation').mkdir(parents=True, exist_ok=True)
        (target_state / 'federation/connections.json').write_text(
            json.dumps(_valid_oauth2_config('http://127.0.0.1:15199')), encoding='utf-8',
        )

    monkeypatch.setattr(employee, '_wizard', fake_wizard)
    monkeypatch.setattr('builtins.input', Mock(side_effect=['', '2', '1', '', '', '', '', 'n', '']))
    state2 = tmp_path / 'state-wizard'
    setup_wizard.configure_online(state2)
    assert captured == {'state': state2, 'origin': 'http://127.0.0.1:15199'}
    assert first_install.values(state2 / 'deploy.env')['KBS_KNOWLEDGE_BACKENDS'] == 'dap,weknora'


@pytest.mark.parametrize('mode', ['online', 'offline'])
def test_config_file_minimal_uses_defaults_and_placeholder_models_without_prompt(tmp_path, monkeypatch, mode):
    _clear_env(monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', Mock(side_effect=AssertionError('should not prompt in --config mode')))
    host = 'workswarm.example.org'
    cfg = tmp_path / 'minimal.env'
    cfg.write_text(f'# comment\nKBS_PUBLIC_HOST={host}\nKBS_USER_PORT=16199\n', encoding='utf-8')
    state = tmp_path / f'state-{mode}'
    if mode == 'online':
        setup_wizard.configure_online(state, config_path=cfg)
    else:
        setup_wizard.configure_offline(state, _manifest(), config_path=cfg)
    deploy = first_install.values(state / 'deploy.env')
    assert deploy['KBS_PUBLIC_HOST'] == host
    assert deploy['KBS_WEB_BIND'] == '0.0.0.0'
    assert deploy['KBS_USER_PORT'] == '16199'
    assert deploy['KBS_KNOWLEDGE_BACKENDS'] == 'dap,weknora'
    assert deploy['KBS_AUTH_MODE'] == ('local' if mode == 'online' else 'oauth2-demo')
    assert 'KBS_LLM_API_KEY' not in deploy and 'KBS_LLM_BASE_URL' not in deploy
    model_env = first_install.values(state / 'secrets.env')
    assert model_env['KBS_LLM_BASE_URL'] == first_install.DEMO_OFFLINE
    assert model_env['KBS_LLM_API_KEY']
    assert model_env['DA_KB_CHAT_MODEL'] == 'login-only'
    assert model_env['WEKNORA_CHAT_MODEL'] == 'login-only'
    assert model_env['WEKNORA_EMBED_MODEL'] == 'login-only'
    if os.name != 'nt':
        assert (state / 'secrets.env').stat().st_mode & 0o777 == 0o600


def test_config_file_splits_secrets_and_copies_oauth2_connections(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', Mock(side_effect=AssertionError('should not prompt')))
    work_origin = 'http://workswarm.example.org:16199'  # NOSONAR(S5332) Synthetic test workbench origin.
    conn_file = tmp_path / 'corp-connections.json'
    conn_file.write_text(json.dumps(_valid_oauth2_config(work_origin)), encoding='utf-8')
    token = secrets.token_urlsafe(24)
    cfg = tmp_path / 'corp.env'
    cfg.write_text(
        f'KBS_PUBLIC_HOST=workswarm.example.org\n'
        f'KBS_AUTH_MODE=oauth2\n'
        f'KBS_USER_PORT=16199\n'
        f'KBS_CONNECTIONS_PATH={conn_file}\n'
        f'KBS_LLM_BASE_URL=https://llm.example.org/v1\n'
        f'KBS_LLM_API_KEY={token}\n'
        f'DA_KB_CHAT_MODEL=custom-chat\n',
        encoding='utf-8',
    )
    state = tmp_path / 'state'
    setup_wizard.configure_offline(state, _manifest(), config_path=cfg)
    deploy_text = (state / 'deploy.env').read_text(encoding='utf-8')
    assert token not in deploy_text
    assert 'KBS_LLM_API_KEY' not in deploy_text
    assert 'KBS_CONNECTIONS_PATH' not in deploy_text
    deploy = first_install.values(state / 'deploy.env')
    assert deploy['KBS_AUTH_MODE'] == 'oauth2'
    assert deploy['WORK_ORIGIN'] == work_origin
    secrets_env = first_install.values(state / 'secrets.env')
    assert secrets_env['KBS_LLM_BASE_URL'] == 'https://llm.example.org/v1'
    assert secrets_env['KBS_LLM_API_KEY'] == token
    assert secrets_env['DA_KB_CHAT_MODEL'] == 'custom-chat'
    assert secrets_env['WEKNORA_CHAT_MODEL'] == 'custom-chat'
    assert secrets_env['DA_KB_EMBED_MODEL'] == 'text-embedding-v4'
    assert secrets_env['WEKNORA_EMBED_MODEL'] == 'text-embedding-v4'
    copied = state / 'federation/connections.json'
    assert copied.is_file()
    if os.name != 'nt':
        assert copied.stat().st_mode & 0o777 == 0o600
        assert (state / 'secrets.env').stat().st_mode & 0o777 == 0o600


def test_config_file_errors_on_missing_required_fields(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    # 1. Real LLM base URL without API key
    cfg_no_key = tmp_path / 'no-key.env'
    cfg_no_key.write_text('KBS_LLM_BASE_URL=https://llm.example.org/v1\n', encoding='utf-8')
    with pytest.raises(ValueError, match='KBS_LLM_API_KEY'):
        setup_wizard.configure_online(tmp_path / 's1', config_path=cfg_no_key)

    # 2. API key without LLM base URL
    cfg_no_url = tmp_path / 'no-url.env'
    cfg_no_url.write_text(f'KBS_LLM_API_KEY={secrets.token_urlsafe(16)}\n', encoding='utf-8')
    with pytest.raises(ValueError, match='KBS_LLM_BASE_URL'):
        setup_wizard.configure_online(tmp_path / 's2', config_path=cfg_no_url)

    # 3. oauth2 without KBS_CONNECTIONS_PATH and without pre-existing federation/connections.json
    cfg_no_conn = tmp_path / 'no-conn.env'
    cfg_no_conn.write_text('KBS_AUTH_MODE=oauth2\n', encoding='utf-8')
    with pytest.raises(ValueError, match='KBS_CONNECTIONS_PATH'):
        setup_wizard.configure_offline(tmp_path / 's3', _manifest(), config_path=cfg_no_conn)

    # 4. Missing config file
    with pytest.raises(ValueError, match='未找到有效的配置文件'):
        setup_wizard.configure_online(tmp_path / 's4', config_path=tmp_path / 'missing.env')


def test_env_overrides_config_file_values(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    cfg = tmp_path / 'base.env'
    cfg.write_text(
        'KBS_PUBLIC_HOST=from-file.example.org\n'
        'KBS_AUTH_MODE=local\n'
        'KBS_KNOWLEDGE_BACKENDS=dap\n'
        'KBS_USER_PORT=16199\n',
        encoding='utf-8',
    )
    monkeypatch.setenv('KBS_PUBLIC_HOST', 'from-env.example.org')
    monkeypatch.setenv('KBS_AUTH_MODE', 'oauth2-demo')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', 'weknora')
    monkeypatch.setenv('KBS_USER_PORT', '17199')
    state = tmp_path / 'state'
    setup_wizard.configure_offline(state, _manifest(), config_path=cfg)
    deploy = first_install.values(state / 'deploy.env')
    assert deploy['KBS_PUBLIC_HOST'] == 'from-env.example.org'
    assert deploy['KBS_AUTH_MODE'] == 'oauth2-demo'
    assert deploy['KBS_KNOWLEDGE_BACKENDS'] == 'weknora'
    assert deploy['KBS_USER_PORT'] == '17199'
    assert deploy['KBS_DEMO_IDP_PORT'] == '15198'


def test_install_sh_rejects_unknown_argument():
    bash = shutil.which('bash')
    if bash is None:
        pytest.skip('bash is required')
    result = subprocess.run(  # NOSONAR(S4721) Local syntax/argument check of install.sh
        [bash, str(OFFLINE_DIR / 'install.sh'), '--unknown-flag'],
        capture_output=True, text=True, encoding='utf-8', timeout=10, check=False,
    )
    assert result.returncode != 0
    assert 'Usage: bash install.sh [--config <file>] [--reconfigure]' in result.stderr


def test_online_first_install_still_prompts_when_legacy_deploy_env_exists(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    state = tmp_path / 'state'
    state.mkdir()
    (state / 'deploy.env').write_text('KBS_EDGE_HOSTS=legacy.example.org\n', encoding='utf-8')
    answers = ['', '3', '1', '', '16199', '16200', '9102', '16198', 'n']
    monkeypatch.setattr('builtins.input', Mock(side_effect=answers))
    assert setup_wizard.configure_online(state) is True
    saved = first_install.values(state / 'deploy.env')
    assert saved['KBS_EDGE_HOSTS'] == 'legacy.example.org'
    assert saved['KBS_AUTH_MODE'] == 'oauth2-demo'
    assert saved['KBS_KNOWLEDGE_BACKENDS'] == 'dap,weknora'
    assert saved['KBS_USER_PORT'] == '16199'
    assert saved['KBS_DEMO_IDP_PORT'] == '16198'


def test_initialized_rerun_prints_notice_and_reconfigure_updates_mutable_fields(tmp_path, monkeypatch, capsys):
    _clear_env(monkeypatch)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    state = tmp_path / 'state'
    (state / 'enterprise').mkdir(parents=True)
    (state / 'enterprise/prepared').write_text('1\n', encoding='utf-8')
    (state / 'enterprise/login-mode').write_text('oauth2-demo\n', encoding='utf-8')
    (state / 'enterprise/knowledge-mode').write_text('on\n', encoding='utf-8')
    (state / 'enterprise/backends-mode').write_text('dap,weknora\n', encoding='utf-8')
    (state / 'deploy.env').write_text(
        'KBS_PUBLIC_HOST=127.0.0.1\nKBS_WEB_BIND=127.0.0.1\nKBS_AUTH_MODE=oauth2-demo\n'
        'KBS_KNOWLEDGE_AUTHZ=on\nKBS_KNOWLEDGE_BACKENDS=dap,weknora\n'
        'KBS_USER_PORT=15199\nKBS_MANAGER_PORT=15200\nKBS_SKILLHUB_PORT=9002\nKBS_DEMO_IDP_PORT=15198\n',
        encoding='utf-8',
    )
    old_key = secrets.token_urlsafe(24)
    (state / 'secrets.env').write_text(
        f"KBS_LLM_BASE_URL='http://127.0.0.1:1/v1'\nKBS_LLM_API_KEY='{old_key}'\n"
        "DA_KB_CHAT_MODEL='login-only'\nDA_KB_EMBED_MODEL='login-only'\n",
        encoding='utf-8',
    )
    assert setup_wizard.configure_online(state) is False
    captured = capsys.readouterr()
    assert '--reconfigure' in captured.err

    # Simulate kbsuite.sh having loaded deploy.env into os.environ before calling setup_wizard
    monkeypatch.setenv('KBS_PUBLIC_HOST', '127.0.0.1')
    monkeypatch.setenv('KBS_USER_PORT', '15199')
    monkeypatch.setenv('KBS_MANAGER_PORT', '15200')
    monkeypatch.setenv('KBS_SKILLHUB_PORT', '9002')
    monkeypatch.setenv('KBS_DEMO_IDP_PORT', '15198')
    new_key = secrets.token_urlsafe(24)
    answers = [
        '', '16199', '16200', '9102', '16198', 'n',
        'https://llm.example.org/v1', 'qwen-max', 'text-embedding-v4',
    ]
    monkeypatch.setattr('builtins.input', Mock(side_effect=answers))
    monkeypatch.setattr(setup_wizard.getpass, 'getpass', Mock(return_value=new_key))
    assert setup_wizard.configure_online(state, reconfigure=True) is True
    saved = first_install.values(state / 'deploy.env')
    assert saved['KBS_AUTH_MODE'] == 'oauth2-demo'
    assert saved['KBS_KNOWLEDGE_BACKENDS'] == 'dap,weknora'
    assert saved['KBS_USER_PORT'] == '16199'
    assert saved['KBS_SKILLHUB_ORIGIN'] == 'http://127.0.0.1:9102'
    saved_secrets = first_install.values(state / 'secrets.env')
    assert saved_secrets['KBS_LLM_BASE_URL'] == 'https://llm.example.org/v1'
    assert saved_secrets['KBS_LLM_API_KEY'] == new_key
    assert saved_secrets['DA_KB_CHAT_MODEL'] == 'qwen-max'
    assert saved_secrets['WEKNORA_CHAT_MODEL'] == 'qwen-max'


def test_reconfigure_rejects_changing_locked_auth_or_backends_via_config(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    state = tmp_path / 'state'
    (state / 'enterprise').mkdir(parents=True)
    (state / 'enterprise/prepared').write_text('1\n', encoding='utf-8')
    (state / 'enterprise/login-mode').write_text('local\n', encoding='utf-8')
    (state / 'enterprise/knowledge-mode').write_text('on\n', encoding='utf-8')
    (state / 'enterprise/backends-mode').write_text('dap,weknora\n', encoding='utf-8')
    (state / 'deploy.env').write_text(
        'KBS_PUBLIC_HOST=127.0.0.1\nKBS_AUTH_MODE=local\nKBS_KNOWLEDGE_BACKENDS=dap,weknora\n',
        encoding='utf-8',
    )
    bad_auth = tmp_path / 'bad-auth.env'
    bad_auth.write_text('KBS_AUTH_MODE=oauth2\n', encoding='utf-8')
    with pytest.raises(ValueError, match='登录认证方式已锁定为 local'):
        setup_wizard.configure_offline(state, _manifest(), config_path=bad_auth, reconfigure=True)

    bad_backends = tmp_path / 'bad-backends.env'
    bad_backends.write_text('KBS_KNOWLEDGE_BACKENDS=dap\n', encoding='utf-8')
    with pytest.raises(ValueError, match='知识库后端已锁定为 dap,weknora'):
        setup_wizard.configure_offline(state, _manifest(), config_path=bad_backends, reconfigure=True)

    good_cfg = tmp_path / 'good.env'
    good_cfg.write_text('KBS_USER_PORT=17199\nKBS_MANAGER_PORT=17200\n', encoding='utf-8')
    assert setup_wizard.configure_offline(state, _manifest(), config_path=good_cfg, reconfigure=True) is True
    saved = first_install.values(state / 'deploy.env')
    assert saved['KBS_USER_PORT'] == '17199'
    assert saved['KBS_MANAGER_PORT'] == '17200'
    assert saved['KBS_AUTH_MODE'] == 'local'

