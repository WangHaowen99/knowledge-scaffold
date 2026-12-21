"""Enterprise publish policy applied to the pinned Hub without changing its source."""

import sys

import plugins_market.services.plugin as plugin_service
from plugins_market.core.errors import PublishError
from plugins_market.imports.publish_wrap import PublishMetadataOverrides, prepare_publish_zip_content
from plugins_market.validation import extract_plugin_metadata

# System plugins extend the shared execution process, so only the system channel (Manager) may publish them.
RESERVED_TYPES = frozenset({'system-plugin'})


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
