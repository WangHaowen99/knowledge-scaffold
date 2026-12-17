"""Safe schema 0.1 packages and strictly limited mapping-derived releases."""
import hashlib
import json
from pathlib import PurePosixPath
import zipfile

import yaml

from .package_contract import PackageError

MAPPING = 'mappings/object-data-mappings.json'


def invalid_package(location, guidance):
    # Only code-defined schema labels and numeric positions belong here;
    # never expose package values, arbitrary keys or parser exception text.
    raise PackageError('invalid_package', f'{location}: {guidance}')


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ValueError('Duplicate or invalid key')
        result[key] = value
    return result


class StrictLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError('Aliases are not supported')
        return super().compose_node(parent, index)


def yaml_mapping(loader, node):
    return unique_pairs([(loader.construct_object(k), loader.construct_object(v)) for k, v in node.value])


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, yaml_mapping)


def parse_yaml(raw):
    # StrictLoader is a SafeLoader that also rejects aliases and duplicate keys.
    loader = StrictLoader(raw)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def validate_mapping(raw, files):
    try:
        value = json.loads(raw, object_pairs_hook=unique_pairs)
    except json.JSONDecodeError as exc:
        invalid_package(MAPPING, f'Invalid JSON at line {exc.lineno}, column {exc.colno}; fix JSON syntax.')
    except (ValueError, RecursionError):
        invalid_package(MAPPING, 'Use valid Unicode JSON with unique string keys and reduce excessive nesting.')
    if not isinstance(value, dict) or set(value) - {'schema_version', 'default_provider_alias', 'objects'}:
        invalid_package(MAPPING, 'Expected an object; only schema_version, default_provider_alias and objects are allowed.')
    if value.get('schema_version') != '0.1' or not isinstance(value.get('objects'), dict):
        invalid_package(MAPPING, 'Set schema_version to the string "0.1" and objects to an object.')
    for object_number, (key, item) in enumerate(value['objects'].items(), 1):
        location = f'{MAPPING}: objects entry #{object_number}'
        if not isinstance(key, str) or f'objects/{key}.md' not in files or key == 'index':
            invalid_package(location, 'Each object key must match an existing objects/<key>.md file; index is reserved.')
        if not isinstance(item, dict) or set(item) - {'provider_alias', 'resource', 'primary_key', 'fields', 'sources', 'policy'}:
            invalid_package(location, 'Expected an object; only provider_alias, resource, primary_key, fields, sources and policy are allowed.')
        if not isinstance(item.get('resource'), str) or not item['resource'] or not isinstance(item.get('fields'), dict):
            invalid_package(location, 'Provide a non-empty resource string and a fields object.')
        for field_number, (field, rule) in enumerate(item['fields'].items(), 1):
            field_location = location + f': fields entry #{field_number}'
            if not isinstance(rule, dict) or set(rule) - {'source', 'source_column', 'type', 'required', 'readable'}:
                invalid_package(field_location, 'Expected an object; only source, source_column, type, required and readable are allowed.')
            if not field or not isinstance(rule.get('source'), str) or not rule['source']:
                invalid_package(field_location, 'Use a non-empty field key and provide a non-empty source string.')
        primary = item.get('primary_key', [])
        if not isinstance(primary, list) or any(not isinstance(k, str) or k not in item['fields'] for k in primary):
            invalid_package(location + ': primary_key', 'Expected an array of string keys defined in this object’s fields.')
        sources = item.get('sources', [])
        if not isinstance(sources, list):
            invalid_package(location + ': sources', 'Expected an array of source objects.')
        for source_number, source in enumerate(sources, 1):
            source_location = f'{MAPPING}: objects entry #{object_number}, sources[{source_number - 1}]'
            if not isinstance(source, dict):
                invalid_package(source_location, 'Expected an object with role, resource and fields properties.')
            if set(source) - {'role', 'resource', 'fields'}:
                hint = ' Remove document_id from the exported source.' if 'document_id' in source else ''
                invalid_package(source_location, 'Unsupported properties; only role, resource and fields are allowed.'
                                + hint + ' Remove other properties and export the package again.')
            if not isinstance(source.get('resource'), str) or not isinstance(source.get('fields'), dict):
                invalid_package(source_location, 'Provide resource as a string and fields as an object.')
            for key, rule in source['fields'].items():
                if key not in item['fields'] or not isinstance(rule, dict) or set(rule) != {'source_column'}:
                    invalid_package(source_location + ': fields', 'Each key must exist in the parent object’s fields; each rule must contain only source_column with a string value.')
                if not isinstance(rule['source_column'], str):
                    invalid_package(source_location + ': fields', 'Each key must exist in the parent object’s fields; each rule must contain only source_column with a string value.')
        policy = item.get('policy', {})
        if not isinstance(policy, dict) or set(policy) - {'read_only', 'max_rows', 'require_user_filter'}:
            invalid_package(location + ': policy', 'Expected an object; only read_only, max_rows and require_user_filter are allowed.')
    # Runtime bindings and connection material are never part of this contract.
    def portable(node):
        if isinstance(node, dict):
            for key, child in node.items():
                if key.lower() in {'password', 'token', 'secret', 'connection_string', 'url', 'host', 'port'}:
                    invalid_package(MAPPING, 'Runtime binding is forbidden: remove connection properties, URLs and key/certificate material; configure runtime bindings outside the package.')
                portable(child)
        elif isinstance(node, list):
            for child in node:
                portable(child)
        elif isinstance(node, str) and ('://' in node or '-----BEGIN ' in node):
            invalid_package(MAPPING, 'Runtime binding is forbidden: remove connection properties, URLs and key/certificate material; configure runtime bindings outside the package.')
    portable(value)


def _is_legacy_decision_v2(parts):
    if len(parts) != 2 or parts[0] != 'operations':
        return False
    return parts[1].endswith('.decision.yaml')


def _is_centralized_decision_v2(parts):
    if len(parts) != 4 or parts[0] != 'solver':
        return False
    if not parts[1]:
        return False
    return parts[2] == '03-contracts-and-templates' and parts[3] == 'decision.yaml'


def _has_decision_v2_contract(files):
    for name in files:
        parts = PurePosixPath(name).parts
        if _is_legacy_decision_v2(parts) or _is_centralized_decision_v2(parts):
            return True
    return False


def inspect_package(store, path, ontology_id, version):
    infos = store.inspect_zip(path)
    try:
        roots = {PurePosixPath(i.filename).parts[0] for i in infos}
        if roots != {ontology_id}:
            invalid_package('ZIP root', 'Place all files under one directory whose name matches the publication ontology_id.')
        files = {}
        with zipfile.ZipFile(path) as archive:
            for member_number, info in enumerate(infos, 1):
                if info.is_dir():
                    continue
                if info.file_size > max(info.compress_size, 1) * 1000:
                    invalid_package(f'ZIP member #{member_number}', 'Compression ratio exceeds 1000:1; reduce repetitive content or export with lower compression.')
                relative = info.filename[len(ontology_id) + 1:]
                with archive.open(info) as stream:
                    files[relative] = hashlib.file_digest(stream, 'sha256').hexdigest()
            manifest_path = f'{ontology_id}/manifest.yaml'
            if 'manifest.yaml' not in files:
                invalid_package('manifest.yaml', 'Required file is missing; place manifest.yaml directly under the package root.')
            if archive.getinfo(manifest_path).file_size > 65536:
                invalid_package('manifest.yaml', 'Size exceeds 65536 bytes; reduce manifest content.')
            try:
                manifest = parse_yaml(archive.read(manifest_path))
            except yaml.YAMLError as exc:
                mark = getattr(exc, 'problem_mark', None)
                position = f' at line {mark.line + 1}, column {mark.column + 1}' if mark else ''
                invalid_package('manifest.yaml', 'Invalid YAML' + position + '; fix syntax and use standard safe YAML types.')
            except (ValueError, TypeError, RecursionError):
                invalid_package('manifest.yaml', 'Use valid Unicode YAML with unique string keys, no aliases and no excessive nesting.')
            identity = {'id': ontology_id, 'version': version, 'kind': 'ontology-package'}
            if not isinstance(manifest, dict):
                invalid_package('manifest.yaml', 'Expected a YAML mapping of manifest fields.')
            for key, expected in identity.items():
                if manifest.get(key) != expected:
                    guidance = ('Set kind to ontology-package.' if key == 'kind' else
                                'Make this field match the publication request and export the package again.')
                    invalid_package(f'manifest.yaml: {key}', guidance)
            if manifest.get('schema_version') not in ('0.1', '0.2'):
                invalid_package('manifest.yaml: schema_version',
                                'Expected the string "0.1" or "0.2". Quote the YAML value, '
                                'for example: schema_version: "0.1"; unquoted 0.1 is a number.')
            if manifest.get('schema_version') == '0.2' and manifest.get('solver_layout') != 'operation-centric.v1':
                if manifest.get('solver_layout') or not _has_decision_v2_contract(files):
                    invalid_package(
                        'manifest.yaml: solver_layout',
                        'Schema 0.2 requires solver_layout: operation-centric.v1 or a decision.v2 contract.',
                    )
            if any(not isinstance(manifest.get(k), str) for k in ('name', 'description')):
                invalid_package('manifest.yaml: name / description', 'Both fields are required and must be strings; quote scalar values if necessary.')
            if not {'objects/index.md', 'operations/index.md'} <= files.keys():
                invalid_package('package indexes', 'Include both objects/index.md and operations/index.md under the package root.')
            # Schema 0.1 indexes are Markdown. Reject references to absent local files.
            import re
            for file_number, name in enumerate(files, 1):
                if name.endswith('/index.md'):
                    index_location = f'ZIP file #{file_number} (index.md)'
                    if archive.getinfo(ontology_id + '/' + name).file_size > 1024**2:
                        invalid_package(index_location, 'Size exceeds 1048576 bytes; split content into separate documents.')
                    try:
                        text = archive.read(ontology_id + '/' + name).decode('utf-8')
                    except UnicodeError:
                        invalid_package(index_location, 'Invalid UTF-8; save the index with UTF-8 encoding.')
                    for link_number, target in enumerate(re.findall(r'\]\(([^)]+)\)', text), 1):
                        if '://' in target or target.startswith('#'):
                            continue
                        target = target.split('#')[0]
                        relative = (PurePosixPath(name).parent / target).as_posix()
                        if relative not in files:
                            invalid_package(index_location + f': link #{link_number}', 'Local Markdown link target is absent; include the target file and use an exact relative path, without parent-directory (..) segments.')
            if MAPPING in files:
                if archive.getinfo(ontology_id + '/' + MAPPING).file_size > 4 * 1024**2:
                    invalid_package(MAPPING, 'Size exceeds 4194304 bytes; reduce mapping content.')
                validate_mapping(archive.read(ontology_id + '/' + MAPPING), files)
        return manifest, files
    except (ValueError, TypeError, KeyError, yaml.YAMLError, RecursionError) as exc:
        raise PackageError('invalid_package', 'Package structure could not be parsed; check manifest YAML, mapping JSON, string keys, encoding and nesting depth.') from exc


def validate_derivation(store, new_path, receipt, base_path=None, base_receipt=None):
    manifest, files = inspect_package(store, new_path, receipt['ontology_id'], receipt['version'])
    if receipt['change_type'] != 'mapping_update':
        return
    before, previous = inspect_package(store, base_path, receipt['ontology_id'], base_receipt['version'])
    manifest.pop('version')
    before.pop('version')
    # Current 0.1 export has no derived checksum index. All other manifest fields
    # and Markdown indexes remain unchanged; future schemas need explicit rules.
    def unchanged(values):
        return {k: v for k, v in values.items() if k not in (MAPPING, 'manifest.yaml')}

    if MAPPING not in files:
        raise PackageError('mapping_scope_violation', f'{MAPPING}: mapping_update requires this file; include it and retry.', 409)
    if manifest != before:
        raise PackageError('mapping_scope_violation', 'Mapping publication changes knowledge content: manifest.yaml must match the base release except for version; restore other manifest fields.', 409)
    if unchanged(files) != unchanged(previous):
        raise PackageError('mapping_scope_violation', 'Mapping publication changes knowledge content: only mappings/object-data-mappings.json and manifest.yaml version may change; restore all other files to the base release or publish a content update.', 409)
