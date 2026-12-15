"""Canonical mapping identity, including optional read-only Catalog bindings."""
import hashlib
import json
import re


def effective_digest(mode, content_digest, extension, mapping):
    if extension is None:
        return content_digest
    if (mode != 'api' or not isinstance(extension, dict) or set(extension) != {'version', 'objects'}
            or extension['version'] != 'api-v1' or not isinstance(extension['objects'], dict)
            or not extension['objects'] or not extension['objects'].keys() <= mapping['objects'].keys()):
        raise ValueError('invalid_extension')
    for name, rule in extension['objects'].items():
        if (not isinstance(rule, dict) or set(rule) != {'operation_id', 'parameters', 'items_path'}
                or not isinstance(rule['parameters'], dict) or len(rule['parameters']) > 256
                or not isinstance(rule['operation_id'], str) or not re.fullmatch(r'[\w-]{1,128}', rule['operation_id'])
                or not isinstance(rule['items_path'], str) or not re.fullmatch(r'\w{1,64}(?:\.\w{1,64}){0,5}', rule['items_path'])):
            raise ValueError('invalid_operation')
        seen = set()
        for parameter, reference in rule['parameters'].items():
            if (not re.fullmatch(r'\w{1,64}', parameter) or not isinstance(reference, dict) or set(reference) != {'field'}
                    or not isinstance(reference['field'], str) or reference['field'] not in mapping['objects'][name]['fields']
                    or reference['field'] in seen):
                raise ValueError('invalid_parameter')
            seen.add(reference['field'])
    payload = dict(mode=mode, content_digest=content_digest, binding_extension=extension)
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    return 'sha256:' + hashlib.sha256(raw).hexdigest()
