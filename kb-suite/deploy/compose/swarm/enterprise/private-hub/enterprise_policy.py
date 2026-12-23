"""Enterprise publish policy applied to the pinned Hub without changing its source."""

import json
import sys
from pathlib import PurePosixPath, PureWindowsPath

import plugins_market.services.plugin as plugin_service
from plugins_market.core.errors import PublishError
from plugins_market.imports.publish_wrap import PublishMetadataOverrides, prepare_publish_zip_content
from plugins_market.validation import extract_plugin_metadata
from plugins_market.validation.constants import MAX_JSON_BYTES
from plugins_market.validation.zip_utils import DecompressCounter, open_zip_bytes, safe_read_zip_member

# System plugins extend the shared execution process, so only the system channel (Manager) may publish them.
RESERVED_TYPES = frozenset({'system-plugin'})


def validate_runtime_bundle(content):
    metadata = extract_plugin_metadata(content)
    kind = metadata.get('plugin_type')
    if kind not in {'agent-template', 'agent-group', 'agent-mcp'}:
        return metadata
    try:
        with open_zip_bytes(content) as archive:
            names = {item.filename for item in archive.infolist() if not item.is_dir()}
            top, = [name.split('/')[0] for name in names if name.count('/') == 1 and name.endswith('/plugin.yaml')]
            prefix = f"{top}/{metadata['name']}/"
            budget = DecompressCounter(MAX_JSON_BYTES)

            def manifest(folder):
                data = json.loads(safe_read_zip_member(archive, folder + 'manifest.json', budget))
                if not isinstance(data, dict):
                    raise ValueError
                return data

            data = manifest(prefix)
            if kind == 'agent-template':
                validate_expert(data, prefix, names)
            elif kind == 'agent-group':
                members = data.get('agents')
                if not isinstance(members, list) or 'leader' not in members or len(set(members)) != len(members):
                    raise ValueError
                for member in members:
                    if not isinstance(member, str) or not member:
                        raise ValueError
                    if '/' in member or '\\' in member:
                        raise ValueError
                    folder = f'{prefix}agents/{member}/'
                    validate_expert(manifest(folder), folder, names)
                    rules = any(item.startswith(folder + 'AGENT.') and item.endswith('.md') and
                                '/' not in item[len(folder):] for item in names)
                    if rules != (member == 'leader'):
                        raise ValueError
            elif data.get('id') != metadata['name']:
                raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise PublishError(code=400, error='invalid_plugin_structure',
                           message='请检查连接器 ID、专家人设文件、连接器引用及专家团成员清单和负责人规则') from exc
    return metadata


def validate_expert(data, prefix, names):
    persona = data['persona']['dir']
    if not isinstance(persona, str) or data.get('package_type') != 'agent_template':
        raise ValueError
    folder = PurePosixPath(persona.strip().replace('\\', '/'))
    if not folder.parts or '..' in folder.parts:
        raise ValueError
    if folder.is_absolute() or PureWindowsPath(persona).drive:
        raise ValueError
    if not any(item.startswith(f'{prefix}{folder}/') and item.endswith('.md') for item in names):
        raise ValueError
    links = data.get('mcps', [])
    if not isinstance(links, list) or any(not isinstance(link, dict) or not isinstance(link.get('connector'), str)
                                          or not link['connector'].strip() for link in links):
        raise ValueError


def package_type(content, filename):
    try:
        wrapped = prepare_publish_zip_content(content, filename=filename, overrides=PublishMetadataOverrides(),
                                              default_author='enterprise')
        return (extract_plugin_metadata(wrapped).get('plugin_type') or '').strip().lower()
    except Exception:  # noqa: BLE001 -- malformed packages are reported by the Hub's own validation
        return ''


def guard(publish):
    def guarded(*args, **kwargs):
        if not kwargs.get('is_system_token') and package_type(kwargs.get('content') or b'',
                                                               kwargs.get('filename')) in RESERVED_TYPES:
            raise PublishError(code=403, error='plugin_type_publish_disabled',
                               message='企业广场不接受用户发布系统插件，请联系平台管理员')
        return publish(*args, **kwargs)
    guarded.enterprise_guarded = True
    return guarded


def apply():
    """Rebind every imported reference, since routers import the publish function by name."""
    plugin_service.extract_plugin_metadata = validate_runtime_bundle
    original = plugin_service.publish
    if getattr(original, 'enterprise_guarded', False):
        return 0
    guarded = guard(original)
    bound = 0
    for module in list(sys.modules.values()):
        if not getattr(module, '__name__', '').startswith('plugins_market'):
            continue
        for name, value in list(vars(module).items()):
            if value is original:
                setattr(module, name, guarded)
                bound += 1
    return bound
