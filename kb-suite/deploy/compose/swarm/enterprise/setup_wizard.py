"""Shared first-install interactive and config-file setup for online and offline deployments."""

import getpass
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys
from urllib.parse import urlsplit, urlunsplit

import desktop_tls
import employee
import first_install

LOG = logging.Logger('enterprise.setup_wizard', level=logging.INFO)
AUTH_MODES = ('local', 'oauth2', 'oauth2-demo')
AUTHZ_MODES = ('on', 'off')
CORE_PORTS = (
    ('KBS_USER_PORT', '用户端端口', 15199),
    ('KBS_MANAGER_PORT', '管理台端口', 15200),
    ('KBS_SKILLHUB_PORT', '企业广场端口', 9002),
)
DEMO_PORT = ('KBS_DEMO_IDP_PORT', '模拟 IdP 端口', 15198)
ADVANCED_PORTS = (
    ('KBGW_PORT', '知识网关本机端口', 5195),
    ('LF_ENGINE_PORT', 'LoopForest 引擎本机端口', 5196),
    ('DA_ENGINE_PORT', 'DeepAnalyze 引擎本机端口', 5197),
)
PORTS = {
    'KBS_USER_PORT': 15199,
    'KBS_MANAGER_PORT': 15200,
    'KBS_SKILLHUB_PORT': 9002,
    'KBGW_PORT': 5195,
    'LF_ENGINE_PORT': 5196,
    'DA_ENGINE_PORT': 5197,
}
MODEL_KEYS = (
    'KBS_LLM_BASE_URL', 'KBS_LLM_API_KEY', 'DA_KB_CHAT_MODEL', 'DA_KB_EMBED_MODEL',
    'DA_MODEL_NAME', 'LF_MODEL_NAME', 'WEKNORA_CHAT_MODEL', 'WEKNORA_EMBED_MODEL',
    'WEKNORA_EMBED_DIM',
)
CHAT_MODEL_ALIASES = ('DA_MODEL_NAME', 'LF_MODEL_NAME', 'WEKNORA_CHAT_MODEL')
SECRET_EXCLUDED_KEYS = set(MODEL_KEYS) | {'KBS_CONNECTIONS_PATH', 'KBS_DEPLOY_CONFIG'}
DEFAULT_ENTERPRISE_DIR = Path(__file__).resolve().parent


def _prompt_log(*, newline=True):
    logger = logging.Logger('enterprise.setup_wizard.prompt', level=logging.INFO)
    handler = logging.StreamHandler()
    if not newline:
        handler.terminator = ''
    logger.addHandler(handler)
    return logger


def _ask_line(label):
    prompt = _prompt_log(newline=False)
    prompt.info('%s', label)
    return input().strip()


def web_origin(host, port):
    return urlunsplit(('http', f'{host}:{int(port)}', '', '', ''))


def packaged_backends(manifest):
    raw = tuple(manifest.get('backends') or ('dap',))
    builtin = employee.BUILTIN_BACKENDS
    if not raw or any(name not in builtin for name in raw) or len(set(raw)) != len(raw):
        raise ValueError('离线包 images.json 中的知识库后端列表无效')
    return tuple(name for name in builtin if name in raw)


def default_auth_mode(manifest):
    if not manifest:
        return 'local'
    mode = manifest.get('default_auth_mode', 'local')
    return mode if mode in AUTH_MODES else 'local'


def _strip_env_value(raw):
    text = raw.strip()
    if not text:
        return ''
    if text[0] in ('"', "'"):
        quote = text[0]
        end = text.find(quote, 1)
        if end == -1:
            raise ValueError(f'配置值引号未闭合：{raw}')
        return text[1:end]
    if ' #' in text:
        text = text.split(' #', 1)[0]
    return text.strip()


def parse_config_file(config_path):
    candidate = Path(config_path).expanduser()
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError(f'未找到有效的配置文件（不支持符号链接）：{candidate}')
    parsed = {}
    lines = candidate.read_text(encoding='utf-8-sig').splitlines()
    for lineno, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[len('export '):].lstrip()
        key, sep, value = line.partition('=')
        key = key.strip()
        if not sep or not key or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
            raise ValueError(f'配置文件 {candidate} 第 {lineno} 行格式无效：{raw_line}')
        parsed[key] = _strip_env_value(value)
    if 'KBS_LOGIN_MODE' in parsed:
        raise ValueError('配置文件中的 KBS_LOGIN_MODE 已停用，请改用 KBS_AUTH_MODE（local / oauth2 / oauth2-demo）')
    return candidate.resolve(), parsed


def _configured(key, file_values):
    env_value = os.getenv(key, '').strip()
    if env_value:
        return env_value
    return file_values.get(key, '').strip()


def _ask_secret(label):
    prompt = _prompt_log(newline=False)
    prompt.info('%s', label)
    return getpass.getpass('').strip()


def _select_host(file_values, interactive, *, existing=None):
    existing = existing or {}
    default_host = (existing.get('KBS_PUBLIC_HOST') or '127.0.0.1').strip().lower()
    host = _configured('KBS_PUBLIC_HOST', file_values).lower()
    if not host and interactive:
        host = _ask_line(f'浏览器访问的主机名或 IPv4 地址（不带协议和端口）[{default_host}]: ').lower()
    host = host or default_host
    if not re.fullmatch('[a-z0-9][a-z0-9.-]*', host) or host == '0.0.0.0':
        raise ValueError('KBS_PUBLIC_HOST 需填写浏览器可访问的主机名或 IPv4 地址（不含协议和端口）')
    default_bind = '127.0.0.1' if host in ('localhost', '127.0.0.1') else '0.0.0.0'
    saved_bind = (existing.get('KBS_WEB_BIND') or '').strip()
    if saved_bind and host == default_host:
        default_bind = saved_bind
    raw_bind = _configured('KBS_WEB_BIND', file_values) or _configured('ENT_WEB_BIND', file_values) or default_bind
    try:
        bind = str(ipaddress.IPv4Address(raw_bind))
    except ValueError as exc:
        raise ValueError(f'KBS_WEB_BIND 必须是合法的 IPv4 地址：{raw_bind}') from exc
    return host, bind


def _desktop_settings(host, port, bind, file_values):
    origin = _configured('IDENTITY_DESKTOP_SERVER_ORIGIN', file_values)
    if origin:
        target = desktop_tls.endpoint({'IDENTITY_DESKTOP_SERVER_ORIGIN': origin})
        if not target.auto_tls or target.host != host or target.port != port:
            raise ValueError('Set IDENTITY_DESKTOP_SERVER_ORIGIN to the HTTPS origin of KBS_PUBLIC_HOST:KBS_USER_PORT')
    ent_port = _configured('ENT_WEB_PORT', file_values)
    ent_bind = _configured('ENT_WEB_BIND', file_values)
    port_mismatch = bool(ent_port) and int(ent_port) != port
    bind_mismatch = bool(ent_bind) and ent_bind != bind
    if port_mismatch or bind_mismatch:
        raise ValueError('ENT_WEB_PORT and ENT_WEB_BIND must match KBS_USER_PORT and KBS_WEB_BIND')
    return origin


def _select_auth_mode(default_mode, host, file_values, interactive):
    mode = _configured('KBS_AUTH_MODE', file_values)
    notice = _prompt_log()
    if not mode and interactive:
        default_index = str(AUTH_MODES.index(default_mode) + 1)
        notice.info('请选择登录认证方式：')
        notice.info('  1) local        企业版原生认证（Swarm 自带账号）')
        notice.info('  2) oauth2       真实企业统一认证（OAuth 2.0，需配置 connections.json）')
        notice.info('  3) oauth2-demo  模拟企业统一认证（本机回环演示，不支持远程访问）')
        mapping = {
            '1': 'local', '2': 'oauth2', '3': 'oauth2-demo',
            'local': 'local', 'oauth2': 'oauth2', 'oauth2-demo': 'oauth2-demo',
        }
        while True:
            answer = _ask_line(f'请输入 1/2/3（默认 {default_index}: {default_mode}）: ') or default_index
            selected = mapping.get(answer)
            if selected is not None:
                mode = selected
                break
            notice.info('请输入 1、2 或 3。')
    mode = mode or default_mode
    if mode not in AUTH_MODES:
        raise ValueError('KBS_AUTH_MODE 只能是 local、oauth2 或 oauth2-demo')
    if mode == 'oauth2-demo' and host not in ('127.0.0.1', 'localhost'):
        notice.warning(
            '提示：oauth2-demo 模拟 IdP 仅支持本机回环 127.0.0.1 访问，'
            '内网远程访问（%s）建议选择 oauth2 或 local。', host,
        )
    return mode


def _select_authz_mode(mode, file_values, interactive):
    if mode == 'offline':
        configured = file_values.get('KBS_KNOWLEDGE_AUTHZ', '').strip()
        env_val = os.getenv('KBS_KNOWLEDGE_AUTHZ', '').strip()
        disabled_by_env = bool(env_val) and env_val != 'on'
        disabled_by_file = bool(configured) and configured != 'on'
        if disabled_by_env or disabled_by_file:
            raise ValueError('离线安装包固定启用知识权限栈（KBS_KNOWLEDGE_AUTHZ=on），不支持设为 off')
        return 'on'
    authz = _configured('KBS_KNOWLEDGE_AUTHZ', file_values)
    notice = _prompt_log()
    if not authz and interactive:
        notice.info('请选择知识权限管理体系：')
        notice.info('  1) on   启动 OpenFGA + authz + authz-admin 知识权限栈（网关 enforce，默认）')
        notice.info('  2) off  不启动权限栈，使用旧版 WeKnora + DA + OJW 与原生服务密钥')
        mapping = {'1': 'on', '2': 'off', 'on': 'on', 'off': 'off'}
        while True:
            answer = _ask_line('请输入 1/2（默认 1: on）: ') or '1'
            selected = mapping.get(answer)
            if selected is not None:
                authz = selected
                break
            notice.info('请输入 1 或 2。')
    authz = authz or 'on'
    if authz not in AUTHZ_MODES:
        raise ValueError('KBS_KNOWLEDGE_AUTHZ 只能是 on 或 off')
    return authz


def parse_backends(raw, allowed):
    names = tuple(item.strip() for item in raw.split(',') if item.strip())
    if not names or len(set(names)) != len(names) or any(name not in allowed for name in names):
        raise ValueError(f'知识后端需为可选后端的非空子集（可选：{",".join(allowed)}）')
    return tuple(name for name in allowed if name in names)


def _select_backends(allowed, file_values, interactive, *, mode):
    default_text = ','.join(allowed)
    raw = _configured('KBS_KNOWLEDGE_BACKENDS', file_values)
    notice = _prompt_log()
    if not raw and interactive:
        if len(allowed) == 1:
            notice.info('当前内置知识后端：%s（默认启用）', default_text)
            raw = default_text
        else:
            label = '已打包' if mode == 'offline' else '内置可选'
            notice.info(
                '请选择要启用的知识后端（%s：%s；可直接回车全部启用，或输入子集如 dap / weknora）：',
                label, default_text,
            )
            while True:
                answer = _ask_line(f'知识后端 [{default_text}]: ') or default_text
                try:
                    return parse_backends(answer, allowed)
                except ValueError as exc:
                    notice.info('%s', exc)
    return parse_backends(raw or default_text, allowed)


def _validate_port(raw, key, *, forbid=()):
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f'{key} 需为 1024..65535 之间的整数') from exc
    if not 1024 <= port <= 65535 or port in forbid:
        extra = f'，且不能为 {",".join(str(item) for item in forbid)}' if forbid else ''
        raise ValueError(f'{key} 需在 1024..65535 之间{extra}')
    return port


def _ask_port(key, label, default, file_values, interactive, *, forbid=()):
    preset = _configured(key, file_values)
    if preset:
        return _validate_port(preset, key, forbid=forbid)
    if not interactive:
        return _validate_port(str(default), key, forbid=forbid)
    notice = _prompt_log()
    while True:
        raw = _ask_line(f'{label} {key} [{default}]: ') or str(default)
        try:
            return _validate_port(raw, key, forbid=forbid)
        except ValueError as exc:
            notice.info('%s', exc)


def _saved_port(existing, key, default):
    raw = (existing or {}).get(key, '').strip()
    if raw:
        try:
            return _validate_port(raw, key)
        except ValueError:
            pass
    return default


def _select_ports(auth_mode, file_values, interactive, *, existing=None):
    notice = _prompt_log()
    existing = existing or {}
    while True:
        ports = {}
        for key, label, default in CORE_PORTS:
            saved_default = _saved_port(existing, key, default)
            if key == 'KBS_USER_PORT' and not _configured(key, file_values):
                ent_port = _configured('ENT_WEB_PORT', file_values)
                if ent_port:
                    ports[key] = _validate_port(ent_port, 'ENT_WEB_PORT')
                    continue
            ports[key] = _ask_port(key, label, saved_default, file_values, interactive)
        if auth_mode == 'oauth2-demo':
            key, label, default = DEMO_PORT
            saved = _saved_port(existing, key, default)
            if saved == 8770:
                saved = default
            ports[key] = _ask_port(key, label, saved, file_values, interactive, forbid=(8770,))
        edit_advanced = False
        has_advanced = any(_configured(key, file_values) for key, _, _ in ADVANCED_PORTS)
        adv_defaults = [(key, label, _saved_port(existing, key, default)) for key, label, default in ADVANCED_PORTS]
        if interactive and not has_advanced:
            answer = _ask_line(
                f'是否修改高级本机端口（知识网关 {adv_defaults[0][2]}、'
                f'LoopForest {adv_defaults[1][2]}、DeepAnalyze {adv_defaults[2][2]}）[y/N]: '
            ).lower()
            edit_advanced = answer in ('y', 'yes')
        for key, label, default in adv_defaults:
            if edit_advanced or _configured(key, file_values):
                ports[key] = _ask_port(key, label, default, file_values, interactive)
            else:
                ports[key] = default
        if len(set(ports.values())) == len(ports):
            return ports
        if not interactive or all(_configured(key, file_values) for key in ports):
            raise ValueError('端口配置存在冲突，请确保所有端口在 1024..65535 之间且互不相同')
        notice.info('端口存在冲突，请重新输入并确保所有端口互不相同。')


def _locate_connections_file(raw_path, *, base_dir=None):
    expanded = Path(raw_path).expanduser()
    candidates = [expanded]
    if base_dir is not None and not expanded.is_absolute():
        candidates.append(base_dir / expanded)
    for item in candidates:
        candidate = item / 'connections.json' if item.is_dir() else item
        if candidate.is_symlink():
            raise ValueError(f'拒绝读取符号链接 connections.json：{candidate}')
        if candidate.is_file():
            return candidate
    raise ValueError(f'未找到有效的 connections.json 文件：{expanded}')


def _with_oauth2_env(work_origin, action):
    previous_origin = os.environ.get('WORK_ORIGIN')
    previous_mode = os.environ.get(employee.MODE)
    os.environ['WORK_ORIGIN'] = work_origin
    os.environ[employee.MODE] = 'oauth2'
    try:
        return action()
    finally:
        if previous_origin is None:
            os.environ.pop('WORK_ORIGIN', None)
        else:
            os.environ['WORK_ORIGIN'] = previous_origin
        if previous_mode is None:
            os.environ.pop(employee.MODE, None)
        else:
            os.environ[employee.MODE] = previous_mode


def _validate_oauth2_config(config, work_origin):
    def run_validate():
        return employee._validate(config)

    return _with_oauth2_env(work_origin, run_validate)


def _run_oauth2_wizard(state, work_origin):
    def run_wizard():
        return employee._wizard(state)

    return _with_oauth2_env(work_origin, run_wizard)


def _install_connections_file(source, state, work_origin):
    config = employee._read(source)
    _validate_oauth2_config(config, work_origin)
    target_dir = state / 'federation'
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = target_dir / 'connections.json'
    if target.is_symlink():
        raise ValueError(f'拒绝覆盖符号链接：{target}')
    tmp = target.with_name(f'.connections.{os.urandom(6).hex()}.tmp')
    try:
        first_install.private_write(tmp, json.dumps(config, indent=2, ensure_ascii=False) + '\n')
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return target


def _connection_origin(state, default_origin):
    target = state / 'federation/connections.json'
    if not target.is_file():
        return default_origin
    entries = employee._read(target).get('connections')
    if not isinstance(entries, list) or not entries or not isinstance(entries[0], dict):
        return default_origin
    return employee.check_config.origin(entries[0].get('redirect_uri', ''), workbench=True) or default_origin


def _configure_oauth2(
    state, work_origin, file_values, *, config_file, config_mode, interactive, enterprise_dir, reconfigure=False,
):
    notice = _prompt_log()
    template = enterprise_dir / 'federation/connections.example.json'
    raw_path = _configured('KBS_CONNECTIONS_PATH', file_values)
    target = state / 'federation/connections.json'
    if raw_path:
        base_dir = config_file.parent if config_file and not os.getenv('KBS_CONNECTIONS_PATH', '').strip() else None
        source = _locate_connections_file(raw_path, base_dir=base_dir)
        _install_connections_file(source, state, work_origin)
        notice.info('已校验并复制 connections.json 到 %s', target)
        return _connection_origin(state, work_origin)
    if target.is_file() and not (reconfigure and interactive):
        config = employee._read(target)
        _validate_oauth2_config(config, work_origin)
        return _connection_origin(state, work_origin)
    if config_mode:
        raise ValueError(
            f'已选择 oauth2 认证，但未提供 KBS_CONNECTIONS_PATH 且 {target} 不存在；'
            f'请在配置文件或环境变量中设置 KBS_CONNECTIONS_PATH 指向已有 connections.json（参考模板：{template}）'
        )
    if not interactive:
        return work_origin
    notice.info('已选择真实企业统一认证（oauth2）。')
    notice.info('connections.json 模板路径：%s', template)
    notice.info('工作台地址：%s（回调路径为 %s/idp/v1/auth/federation/staff/callback）', work_origin, work_origin)
    if reconfigure and target.is_file():
        prompt_text = (
            f'当前已存在 {target}；直接回车保留现有文件，输入新路径替换，或输入 wizard 重新走交互向导: '
        )
    else:
        prompt_text = '请输入已有 connections.json 所在目录或文件路径（直接回车进入交互向导生成）: '
    while True:
        raw = _ask_line(prompt_text)
        if not raw:
            if reconfigure and target.is_file():
                try:
                    config = employee._read(target)
                    _validate_oauth2_config(config, work_origin)
                    return _connection_origin(state, work_origin)
                except ValueError as exc:
                    notice.info('现有 connections.json 校验失败：%s', exc)
                    notice.info('请输入新的文件路径替换，或输入 wizard 重新生成。')
                    continue
            _run_oauth2_wizard(state, work_origin)
            return _connection_origin(state, work_origin)
        if reconfigure and raw.lower() == 'wizard':
            _run_oauth2_wizard(state, work_origin)
            return _connection_origin(state, work_origin)
        try:
            source = _locate_connections_file(raw)
            _install_connections_file(source, state, work_origin)
            notice.info('已校验并复制 connections.json 到 %s', target)
            return _connection_origin(state, work_origin)
        except ValueError as exc:
            notice.info('校验失败：%s', exc)
            notice.info('请修正后重新输入路径，或直接回车/输入 wizard 处理。')


def _validate_secret_value(name, value):
    if any(ch in value for ch in "\r\n'"):
        raise ValueError(f'{name} 包含不支持的换行或单引号字符')


def _write_env_atomic(path, items, *, private=False):
    if path.is_symlink():
        raise ValueError(f'拒绝写入符号链接：{path}')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = ''.join(f'{key}={value}\n' for key, value in items.items())
    tmp = path.with_name(f'.{path.name}.{os.urandom(6).hex()}.tmp')
    try:
        if private:
            first_install.private_write(tmp, text)
        else:
            with tmp.open('w', encoding='utf-8', newline='\n') as stream:
                stream.write(text)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _write_config_models(state, file_values):
    secrets_path = state / 'secrets.env'
    current = first_install.values(secrets_path)
    base_url = _configured('KBS_LLM_BASE_URL', file_values) or current.get('KBS_LLM_BASE_URL', '').strip()
    api_key = _configured('KBS_LLM_API_KEY', file_values) or current.get('KBS_LLM_API_KEY', '').strip()
    if not base_url and not api_key:
        base_url = first_install.DEMO_OFFLINE
        api_key = secrets.token_urlsafe(32)
    elif base_url and not api_key:
        if base_url == first_install.DEMO_OFFLINE:
            api_key = secrets.token_urlsafe(32)
        else:
            raise ValueError('配置文件中填写了 KBS_LLM_BASE_URL，请同时填写 KBS_LLM_API_KEY')
    elif api_key and not base_url:
        raise ValueError('配置文件中填写了 KBS_LLM_API_KEY，请同时填写 KBS_LLM_BASE_URL')
    parsed_url = urlsplit(base_url)
    if parsed_url.scheme not in ('http', 'https') or not parsed_url.hostname:
        raise ValueError('KBS_LLM_BASE_URL 必须是合法的 http:// 或 https:// 模型接口地址')
    is_placeholder = base_url == first_install.DEMO_OFFLINE
    chat_default = 'login-only' if is_placeholder else 'qwen-plus'
    embed_default = 'login-only' if is_placeholder else 'text-embedding-v4'
    chat_model = (
        _configured('DA_KB_CHAT_MODEL', file_values) or current.get('DA_KB_CHAT_MODEL', '').strip() or chat_default
    )
    embed_model = (
        _configured('DA_KB_EMBED_MODEL', file_values) or current.get('DA_KB_EMBED_MODEL', '').strip() or embed_default
    )
    updates = {
        'KBS_LLM_BASE_URL': base_url,
        'KBS_LLM_API_KEY': api_key,
        'DA_KB_CHAT_MODEL': chat_model,
        'DA_KB_EMBED_MODEL': embed_model,
    }
    for alias in CHAT_MODEL_ALIASES:
        updates[alias] = _configured(alias, file_values) or current.get(alias, '').strip() or chat_model
    updates['WEKNORA_EMBED_MODEL'] = (
        _configured('WEKNORA_EMBED_MODEL', file_values) or current.get('WEKNORA_EMBED_MODEL', '').strip() or embed_model
    )
    embed_dim = _configured('WEKNORA_EMBED_DIM', file_values) or current.get('WEKNORA_EMBED_DIM', '').strip()
    if embed_dim:
        if not embed_dim.isdigit() or int(embed_dim) <= 0:
            raise ValueError('WEKNORA_EMBED_DIM 必须是正整数')
        updates['WEKNORA_EMBED_DIM'] = embed_dim
    merged = {}
    for key, val in current.items():
        if key not in updates:
            _validate_secret_value(key, val)
            merged[key] = f"'{val}'"
    for key, val in updates.items():
        _validate_secret_value(key, val)
        merged[key] = f"'{val}'"
    _write_env_atomic(secrets_path, merged, private=True)


def _collect_optional_deploy_fields(file_values, *, mode):
    extras = {}
    fed_only = _configured('IDENTITY_FEDERATION_ONLY', file_values).lower()
    if fed_only:
        if fed_only not in ('true', 'false'):
            raise ValueError('IDENTITY_FEDERATION_ONLY 只能是 true 或 false')
        extras['IDENTITY_FEDERATION_ONLY'] = fed_only
    skillhub_switch = _configured('KBS_PRIVATE_SKILLHUB', file_values)
    if skillhub_switch:
        if skillhub_switch not in ('on', 'off'):
            raise ValueError('KBS_PRIVATE_SKILLHUB 只能是 on 或 off')
        extras['KBS_PRIVATE_SKILLHUB'] = skillhub_switch
    start_timeout = _configured('KBS_START_TIMEOUT', file_values)
    if start_timeout:
        if not start_timeout.isdigit() or int(start_timeout) <= 0:
            raise ValueError('KBS_START_TIMEOUT 必须是正整数')
        extras['KBS_START_TIMEOUT'] = start_timeout
    authz_gw_mode = _configured('KBGW_AUTHZ_MODE', file_values)
    if authz_gw_mode:
        if authz_gw_mode not in ('off', 'shadow', 'enforce'):
            raise ValueError('KBGW_AUTHZ_MODE 只能是 off、shadow 或 enforce')
        extras['KBGW_AUTHZ_MODE'] = authz_gw_mode
    if mode == 'online':
        for key in ('KBS_ENTERPRISE_PROJECT', 'KBS_PROJECT'):
            value = _configured(key, file_values)
            if value:
                extras[key] = value
    return extras


def _print_summary(values):
    notice = _prompt_log()
    auth_desc = {
        'local': 'local（企业版原生认证）',
        'oauth2': 'oauth2（真实企业统一认证，OAuth 2.0）',
        'oauth2-demo': 'oauth2-demo（模拟企业统一认证）',
    }[values['KBS_AUTH_MODE']]
    notice.info('本次部署形态：认证=%s', auth_desc)
    if values.get('KBS_KNOWLEDGE_AUTHZ', 'on') == 'on':
        notice.info('              权限=on（OpenFGA 知识权限栈，知识库后端=%s）', values['KBS_KNOWLEDGE_BACKENDS'])
    else:
        notice.info('              权限=off（旧版 WeKnora + DA + OJW，原生服务密钥）')
    notice.info(
        '              访问主机=%s，端口：用户端=%s，管理台=%s，企业广场=%s',
        values['KBS_PUBLIC_HOST'], values['KBS_USER_PORT'], values['KBS_MANAGER_PORT'], values['KBS_SKILLHUB_PORT'],
    )


def _write_model_updates(state, updates):
    secrets_path = state / 'secrets.env'
    current = first_install.values(secrets_path)
    merged = {}
    for key, val in current.items():
        if key not in updates:
            _validate_secret_value(key, val)
            merged[key] = f"'{val}'"
    for key, val in updates.items():
        _validate_secret_value(key, val)
        merged[key] = f"'{val}'"
    _write_env_atomic(secrets_path, merged, private=True)


def _prompt_reconfigure_models(state, file_values):
    secrets_path = state / 'secrets.env'
    current = first_install.values(secrets_path)
    cur_url = current.get('KBS_LLM_BASE_URL', '').strip() or first_install.DEMO_OFFLINE
    cur_key = current.get('KBS_LLM_API_KEY', '').strip()
    base_url = _configured('KBS_LLM_BASE_URL', file_values)
    if not base_url:
        base_url = _ask_line(f'模型接口地址 KBS_LLM_BASE_URL [{cur_url}]: ') or cur_url
    parsed_url = urlsplit(base_url)
    if parsed_url.scheme not in ('http', 'https') or not parsed_url.hostname:
        raise ValueError('KBS_LLM_BASE_URL 必须是合法的 http:// 或 https:// 模型接口地址')
    is_placeholder = base_url == first_install.DEMO_OFFLINE
    api_key = _configured('KBS_LLM_API_KEY', file_values)
    if not api_key:
        hint = '留空保持不变' if cur_key else ('留空自动生成随机占位密钥' if is_placeholder else '不回显，必填')
        entered_key = _ask_secret(f'模型密钥 KBS_LLM_API_KEY [{hint}]: ')
        api_key = entered_key or cur_key
        if not api_key and is_placeholder:
            api_key = secrets.token_urlsafe(32)
    if not api_key:
        raise ValueError('真实模型接口地址必须提供 KBS_LLM_API_KEY')
    chat_fallback = 'login-only' if is_placeholder else 'qwen-plus'
    embed_fallback = 'login-only' if is_placeholder else 'text-embedding-v4'
    cur_chat = current.get('DA_KB_CHAT_MODEL', '').strip() or chat_fallback
    cur_embed = current.get('DA_KB_EMBED_MODEL', '').strip() or embed_fallback
    chat_model = _configured('DA_KB_CHAT_MODEL', file_values)
    if not chat_model:
        chat_model = _ask_line(f'对话模型名 DA_KB_CHAT_MODEL [{cur_chat}]: ') or cur_chat
    embed_model = _configured('DA_KB_EMBED_MODEL', file_values)
    if not embed_model:
        embed_model = _ask_line(f'向量模型名 DA_KB_EMBED_MODEL [{cur_embed}]: ') or cur_embed
    updates = {
        'KBS_LLM_BASE_URL': base_url,
        'KBS_LLM_API_KEY': api_key,
        'DA_KB_CHAT_MODEL': chat_model,
        'DA_KB_EMBED_MODEL': embed_model,
        'WEKNORA_EMBED_MODEL': _configured('WEKNORA_EMBED_MODEL', file_values) or embed_model,
    }
    for alias in CHAT_MODEL_ALIASES:
        updates[alias] = _configured(alias, file_values) or chat_model
    embed_dim = _configured('WEKNORA_EMBED_DIM', file_values)
    if embed_dim:
        if not embed_dim.isdigit() or int(embed_dim) <= 0:
            raise ValueError('WEKNORA_EMBED_DIM 必须是正整数')
        updates['WEKNORA_EMBED_DIM'] = embed_dim
    _write_model_updates(state, updates)


def _read_lock_file(path):
    if path.is_file():
        return path.read_text(encoding='utf-8').strip()
    return ''


def _locked_settings(state, existing_deploy, *, mode, manifest):
    locked = {}
    login = _read_lock_file(state / 'enterprise/login-mode')
    if login in AUTH_MODES:
        locked['KBS_AUTH_MODE'] = login
    elif (state / 'enterprise/prepared').exists():
        saved = existing_deploy.get('KBS_AUTH_MODE', '').strip()
        locked['KBS_AUTH_MODE'] = saved if saved in AUTH_MODES else default_auth_mode(manifest)
    knowledge = _read_lock_file(state / 'enterprise/knowledge-mode')
    if knowledge in AUTHZ_MODES:
        locked['KBS_KNOWLEDGE_AUTHZ'] = knowledge
    elif mode == 'offline':
        locked['KBS_KNOWLEDGE_AUTHZ'] = 'on'
    elif (state / 'enterprise/prepared').exists():
        saved = existing_deploy.get('KBS_KNOWLEDGE_AUTHZ', '').strip()
        locked['KBS_KNOWLEDGE_AUTHZ'] = saved if saved in AUTHZ_MODES else 'on'
    backends_raw = _read_lock_file(state / 'enterprise/backends-mode')
    if backends_raw:
        allowed = packaged_backends(manifest) if mode == 'offline' else employee.BUILTIN_BACKENDS
        locked['KBS_KNOWLEDGE_BACKENDS'] = ','.join(parse_backends(backends_raw, allowed))
    elif (state / 'enterprise/prepared').exists() and locked.get('KBS_KNOWLEDGE_AUTHZ', 'on') == 'on':
        saved = existing_deploy.get('KBS_KNOWLEDGE_BACKENDS', '').strip()
        allowed = packaged_backends(manifest) if mode == 'offline' else employee.BUILTIN_BACKENDS
        if saved:
            locked['KBS_KNOWLEDGE_BACKENDS'] = ','.join(parse_backends(saved, allowed))
    return locked


def _print_existing_reuse_notice(state, existing_deploy, *, mode):
    notice = _prompt_log()
    auth = _read_lock_file(state / 'enterprise/login-mode') or existing_deploy.get('KBS_AUTH_MODE') or 'local'
    authz = _read_lock_file(state / 'enterprise/knowledge-mode') or existing_deploy.get('KBS_KNOWLEDGE_AUTHZ') or 'on'
    backends = (
        _read_lock_file(state / 'enterprise/backends-mode')
        or existing_deploy.get('KBS_KNOWLEDGE_BACKENDS')
        or ','.join(employee.BUILTIN_BACKENDS)
    )
    host = existing_deploy.get('KBS_PUBLIC_HOST', '127.0.0.1')
    user_port = existing_deploy.get('KBS_USER_PORT', '15199')
    mgr_port = existing_deploy.get('KBS_MANAGER_PORT', '15200')
    hub_port = existing_deploy.get('KBS_SKILLHUB_PORT', '9002')
    cmd_hint = 'bash install.sh --reconfigure' if mode == 'offline' else './kbsuite.sh --reconfigure up'
    dir_hint = (
        'KS_INSTALL_DIR=<新目录> KS_PROJECT=<新前缀>'
        if mode == 'offline'
        else 'KBS_SECRETS_DIR=<新目录> KBS_ENTERPRISE_PROJECT=<新前缀> KBS_PROJECT=<新知识前缀>'
    )
    notice.info(
        '沿用已有配置（%s）：认证=%s，权限=%s%s，主机=%s，端口=%s/%s/%s。',
        state, auth, authz, (f'（后端={backends}）' if authz == 'on' else ''), host, user_port, mgr_port, hub_port,
    )
    notice.info(
        '提示：如需交互修改主机、端口、模型或 connections.json，请运行 %s；如需全新切换认证方式或后端，请更换 %s。',
        cmd_hint, dir_hint,
    )


def _is_initialized(state, *, mode):
    if (state / 'enterprise/prepared').exists() or (state / 'enterprise/login-mode').exists():
        return True
    return mode == 'offline' and (state / 'deploy.env').exists()


def _should_skip(state, *, mode, config_mode, reconfigure):
    if (state / 'enterprise-start.json').exists() or (state / 'enterprise/deploy').exists():
        return True
    initialized = _is_initialized(state, mode=mode)
    if initialized and not reconfigure:
        return True
    if not config_mode and not sys.stdin.isatty():
        if reconfigure:
            raise ValueError('--reconfigure 需要交互终端，或配合 --config <配置文件> 使用')
        return mode == 'online'
    return False


def _resolve_reconfigure_locked(state, existing_deploy, file_values, *, mode, manifest, interactive):
    locked = _locked_settings(state, existing_deploy, mode=mode, manifest=manifest)
    notice = _prompt_log()
    dir_hint = 'KS_INSTALL_DIR=<新目录> KS_PROJECT=<新前缀>' if mode == 'offline' else 'KBS_SECRETS_DIR=<新目录>'
    for key, label in (
        ('KBS_AUTH_MODE', '登录认证方式'),
        ('KBS_KNOWLEDGE_AUTHZ', '知识权限体系'),
        ('KBS_KNOWLEDGE_BACKENDS', '知识库后端'),
    ):
        if key not in locked:
            continue
        requested = _configured(key, file_values)
        if requested:
            if key == 'KBS_KNOWLEDGE_BACKENDS':
                allowed = packaged_backends(manifest) if mode == 'offline' else employee.BUILTIN_BACKENDS
                requested = ','.join(parse_backends(requested, allowed))
            if requested != locked[key]:
                raise ValueError(
                    f'已有实例的{label}已锁定为 {locked[key]}，不支持原地切换为 {requested}；'
                    f'如需切换，请指定新目录重新部署（{dir_hint}）'
                )
    if interactive and locked:
        notice.info(
            '正在重新配置已有实例（%s）；以下项与数据库绑定已锁定，不可原地切换（如需变更请换新目录 %s）：',
            state, dir_hint,
        )
        notice.info(
            '  锁定项：认证=%s，权限=%s%s',
            locked.get('KBS_AUTH_MODE', 'local'),
            locked.get('KBS_KNOWLEDGE_AUTHZ', 'on'),
            (f"，后端={locked['KBS_KNOWLEDGE_BACKENDS']}" if 'KBS_KNOWLEDGE_BACKENDS' in locked else ''),
        )
        notice.info('以下运行配置支持直接修改，直接回车将沿用括号中的当前值：')
    return locked


def configure(state, *, mode, manifest=None, config_path=None, enterprise_dir=None, reconfigure=None):
    state = Path(state)
    enterprise_dir = Path(enterprise_dir) if enterprise_dir is not None else DEFAULT_ENTERPRISE_DIR
    raw_config = config_path if config_path is not None else os.getenv('KBS_DEPLOY_CONFIG', '').strip()
    config_mode = bool(raw_config)
    reconfig_flag = (
        bool(reconfigure) if reconfigure is not None
        else os.getenv('KBS_RECONFIGURE', '').strip().lower() in ('1', 'true', 'yes', 'on')
    )
    existing_deploy = first_install.values(state / 'deploy.env')
    initialized = _is_initialized(state, mode=mode)
    if _should_skip(state, mode=mode, config_mode=config_mode, reconfigure=reconfig_flag):
        if mode == 'offline' and existing_deploy:
            origin = _desktop_settings(
                existing_deploy['KBS_PUBLIC_HOST'],
                int(existing_deploy['KBS_USER_PORT']),
                existing_deploy['KBS_WEB_BIND'],
                {},
            )
            if origin and origin != existing_deploy.get('IDENTITY_DESKTOP_SERVER_ORIGIN'):
                raise ValueError('Reuse the original IDENTITY_DESKTOP_SERVER_ORIGIN for this installation')
        if initialized and (sys.stdin.isatty() or mode == 'offline'):
            _print_existing_reuse_notice(state, existing_deploy, mode=mode)
        return False
    config_file, file_values = (parse_config_file(raw_config) if config_mode else (None, {}))
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    interactive = (not config_mode) and sys.stdin.isatty()
    reconfig_active = reconfig_flag and initialized
    # When reconfiguring, ignore values previously auto-exported from deploy.env by kbsuite.sh
    # so interactive prompts ask with current values as defaults and --config files override prior deploy.env.
    override_keys = (
        ('KBS_PUBLIC_HOST', 'KBS_WEB_BIND', 'KBS_SKILLHUB_BIND', 'KBS_SKILLHUB_ORIGIN', 'KBS_ALLOWED_HOSTS',
         'WORK_ORIGIN', 'KBS_USER_PORT', 'KBS_MANAGER_PORT', 'KBS_SKILLHUB_PORT', 'KBS_DEMO_IDP_PORT',
         'KBGW_PORT', 'LF_ENGINE_PORT', 'DA_ENGINE_PORT')
    )
    saved_env = {}
    if reconfig_active:
        for key in override_keys:
            if key in os.environ and os.environ[key] == existing_deploy.get(key):
                saved_env[key] = os.environ.pop(key)
    try:
        locked = (
            _resolve_reconfigure_locked(
                state, existing_deploy, file_values, mode=mode, manifest=manifest, interactive=interactive,
            )
            if reconfig_active else {}
        )
        host, bind = _select_host(file_values, interactive, existing=existing_deploy)
        if 'KBS_AUTH_MODE' in locked:
            auth_mode = locked['KBS_AUTH_MODE']
        else:
            auth_mode = _select_auth_mode(default_auth_mode(manifest), host, file_values, interactive)
        if 'KBS_KNOWLEDGE_AUTHZ' in locked:
            authz_mode = locked['KBS_KNOWLEDGE_AUTHZ']
        else:
            authz_mode = _select_authz_mode(mode, file_values, interactive)
        backends = None
        if authz_mode == 'on':
            allowed = packaged_backends(manifest) if mode == 'offline' else employee.BUILTIN_BACKENDS
            if 'KBS_KNOWLEDGE_BACKENDS' in locked:
                backends = parse_backends(locked['KBS_KNOWLEDGE_BACKENDS'], allowed)
            else:
                backends = _select_backends(allowed, file_values, interactive, mode=mode)
        ports = _select_ports(auth_mode, file_values, interactive, existing=existing_deploy)
        work_origin = _configured('WORK_ORIGIN', file_values) or web_origin(host, ports['KBS_USER_PORT'])
        if auth_mode == 'oauth2':
            work_origin = _configure_oauth2(
                state, work_origin, file_values,
                config_file=config_file, config_mode=config_mode,
                interactive=interactive, enterprise_dir=enterprise_dir,
                reconfigure=reconfig_active,
            )
        if config_mode:
            _write_config_models(state, file_values)
        elif reconfig_active and interactive:
            _prompt_reconfigure_models(state, file_values)
        existing_hosts = _configured('KBS_ALLOWED_HOSTS', file_values)
        if existing_hosts:
            host_items = [item.strip() for item in existing_hosts.split(',') if item.strip()]
            if host not in host_items:
                host_items.append(host)
            allowed_hosts = ','.join(dict.fromkeys(host_items))
        else:
            allowed_hosts = ','.join(dict.fromkeys(['localhost', '127.0.0.1', 'agentserver', 'gateway', host]))
        skillhub_origin = (
            _configured('KBS_SKILLHUB_ORIGIN', file_values) or web_origin(host, ports['KBS_SKILLHUB_PORT'])
        )
        skillhub_bind = _configured('KBS_SKILLHUB_BIND', file_values) or bind
        values = {}
        for key, val in existing_deploy.items():
            if key not in SECRET_EXCLUDED_KEYS and key not in ('WORK_ORIGIN', 'KBS_DEMO_IDP_PORT'):
                values[key] = val
        values.update(
            ports,
            KBS_AUTH_MODE=auth_mode,
            KBS_KNOWLEDGE_AUTHZ=authz_mode,
            KBS_PUBLIC_HOST=host,
            KBS_WEB_BIND=bind,
            KBS_SKILLHUB_BIND=skillhub_bind,
            KBS_ALLOWED_HOSTS=allowed_hosts,
            KBS_SKILLHUB_ORIGIN=skillhub_origin,
        )
        if backends is not None:
            values['KBS_KNOWLEDGE_BACKENDS'] = ','.join(backends)
        else:
            values.pop('KBS_KNOWLEDGE_BACKENDS', None)
        if auth_mode == 'oauth2' or (auth_mode != 'oauth2-demo' and _configured('WORK_ORIGIN', file_values)):
            values['WORK_ORIGIN'] = work_origin
        if mode == 'offline' or _configured('IDENTITY_DESKTOP_SERVER_ORIGIN', file_values):
            desktop_origin = _desktop_settings(host, ports['KBS_USER_PORT'], bind, file_values)
            if desktop_origin:
                values['IDENTITY_DESKTOP_SERVER_ORIGIN'] = desktop_origin
        values.update(_collect_optional_deploy_fields(file_values, mode=mode))
        filtered = {key: val for key, val in values.items() if key not in SECRET_EXCLUDED_KEYS}
        _write_env_atomic(state / 'deploy.env', filtered, private=False)
        _print_summary(filtered)
        return True
    finally:
        os.environ.update(saved_env)


def configure_online(state, *, config_path=None, enterprise_dir=None, reconfigure=None):
    return configure(
        state, mode='online', manifest=None,
        config_path=config_path, enterprise_dir=enterprise_dir, reconfigure=reconfigure,
    )


def configure_offline(state, manifest, *, config_path=None, enterprise_dir=None, reconfigure=None):
    return configure(
        state, mode='offline', manifest=manifest,
        config_path=config_path, enterprise_dir=enterprise_dir, reconfigure=reconfigure,
    )


def main():
    args = sys.argv[1:]
    reconfigure = False
    if '--reconfigure' in args:
        reconfigure = True
        args = [arg for arg in args if arg != '--reconfigure']
    if len(args) != 2 or args[0] != '--online':
        sys.exit('Usage: setup_wizard.py --online [--reconfigure] <state_dir>')
    configure_online(Path(args[1]), reconfigure=reconfigure or None)


if __name__ == '__main__':
    LOG.addHandler(logging.StreamHandler(sys.stderr))
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f'配置初始化失败：{error}')
