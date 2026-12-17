"""Validation guidance uses entirely synthetic packages and values."""
import io
import json
import zipfile

import pytest

from hub.package_contract import PackageError
from hub.package_validation import MAPPING, inspect_package, validate_mapping
from hub.storage import ArchiveValidationError, Store
from test_packages import archive, mapping


@pytest.mark.parametrize('changes,manifest_changes,expected', [
    ({'manifest.yaml': '['}, None, 'Invalid YAML at line'),
    ({'manifest.yaml': 'a: 1\na: 2'}, None, 'unique string keys'),
    ({'manifest.yaml': 'a: &a demo\nb: *a'}, None, 'no aliases'),
    ({'manifest.yaml': '[]'}, None, 'YAML mapping'),
    (None, {'schema_version': 0.1}, 'Quote the YAML'),
    (None, {'id': 'other_demo'}, 'manifest.yaml: id'),
    (None, {'version': '0.1.2'}, 'manifest.yaml: version'),
    (None, {'kind': 'other'}, 'Set kind'),
    (None, {'schema_version': '0.2'}, 'solver_layout'),
    (None, {'name': None}, 'name / description'),
    ({'objects/index.md': '[demo](missing.md)'}, None, 'link #1'),
    ({'objects/index.md': b'\xff'}, None, 'UTF-8'),
    ({'manifest.yaml': ' ' * 65537}, None, '65536 bytes'),
    ({'objects/index.md': 'x' * (1024**2 + 1)}, None, '1048576 bytes'),
    ({MAPPING: ' ' * (4 * 1024**2 + 1)}, None, '4194304 bytes'),
])
def test_package_diagnostics(tmp_path, changes, manifest_changes, expected):
    # Store uncompressed to test size limits independently from compression ratio.
    data = archive(changes=changes, manifest_changes=manifest_changes)
    path = tmp_path / 'synthetic.zip'
    with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(path, 'w') as out:
        for name in original.namelist():
            out.writestr(name, original.read(name))
    with pytest.raises(PackageError, match=expected) as error:
        inspect_package(Store(tmp_path / 'hub'), path, 'ontology_demo', '0.1.1')
    assert error.value.code == 'invalid_package'


@pytest.mark.parametrize('part,value,expected', [
    ('resource', '', 'non-empty resource'),
    ('fields', [], 'fields object'),
    ('fields', {'field_demo': []}, 'fields entry #1'),
    ('fields', {'field_demo': {'source': ''}}, 'non-empty source'),
    ('primary_key', ['missing'], 'primary_key'),
    ('sources', {}, 'sources'),
    ('sources', [None], 'sources\u005b0\u005d'),
    ('sources', [{'document_id': 'synthetic-value'}], 'Remove document_id'),
    ('sources', [{'resource': 1, 'fields': {}}], 'resource as a string'),
    ('sources', [{'resource': 'table_demo', 'fields': {'missing': {}}}], 'source_column'),
    ('sources', [{'resource': 'table_demo', 'fields': {'field_demo': {'source_column': 1}}}], 'source_column'),
    ('policy', {'unknown': True}, 'policy'),
    ('resource', 'https://service.example.net', 'Runtime binding'),
    ('unknown', 'synthetic-value', 'provider_alias'),
])
def test_mapping_diagnostics(part, value, expected):
    data = mapping()
    data['objects']['object_demo'][part] = value
    with pytest.raises(PackageError) as error:
        validate_mapping(json.dumps(data), {'objects/object_demo.md'})
    assert expected in str(error.value)
    assert 'synthetic-value' not in str(error.value)


@pytest.mark.parametrize('raw,expected', [
    ('{', 'Invalid JSON at line'),
    ('{"objects": {}, "objects": {}}', 'unique string keys'),
    ('[]', 'only schema_version'),
    ('{"schema_version": 0.1, "objects": {}}', 'string "0.1"'),
    ('{"schema_version": "0.1", "objects": {"missing": {}}}', 'existing objects/<key>.md'),
])
def test_mapping_parse_diagnostics(raw, expected):
    with pytest.raises(PackageError) as error:
        validate_mapping(raw, set())
    assert expected in str(error.value)


@pytest.mark.parametrize('names,limits,expected', [
    (['../synthetic-private'], {}, 'unsafe path'),
    (['demo', 'DEMO'], {}, 'duplicate path'),
    (['demo', 'demo/child'], {}, 'parent path'),
    (['demo'], {'max_members': 0}, 'limit is 0'),
    (['demo'], {'max_file': 0}, 'expanded file exceeds 0'),
    (['demo'], {'max_expanded': 0}, 'expanded archive exceeds 0'),
])
def test_archive_diagnostics(tmp_path, names, limits, expected):
    path = tmp_path / 'synthetic.zip'
    with zipfile.ZipFile(path, 'w') as out:
        for name in names:
            out.writestr(name, 'synthetic')
    with pytest.raises(ArchiveValidationError) as error:
        Store(tmp_path / 'hub', **limits).inspect_zip(path)
    assert expected in str(error.value)
    assert 'synthetic-private' not in str(error.value)


@pytest.mark.parametrize('removed,expected', [
    ('manifest.yaml', 'Required file is missing'),
    ('objects/index.md', 'Include both'),
])
def test_missing_package_files(tmp_path, removed, expected):
    path = tmp_path / 'synthetic.zip'
    with zipfile.ZipFile(io.BytesIO(archive())) as original, zipfile.ZipFile(path, 'w') as out:
        for name in original.namelist():
            if name != 'ontology_demo/' + removed:
                out.writestr(name, original.read(name))
    with pytest.raises(PackageError, match=expected):
        inspect_package(Store(tmp_path / 'hub'), path, 'ontology_demo', '0.1.1')


@pytest.mark.parametrize('contract_file', [
    'solver/plan_demo/03-contracts-and-templates/decision.yaml',
    'operations/plan_demo.decision.yaml',
])
def test_schema_0_2_accepts_centralized_and_legacy_decision_v2_without_layout_marker(tmp_path, contract_file):
    data = archive(
        changes={contract_file: 'schema_version: decision.v2\n'},
        manifest_changes={'schema_version': '0.2'},
    )
    path = tmp_path / 'v2.zip'
    path.write_bytes(data)
    manifest, files = inspect_package(Store(tmp_path / 'hub'), path, 'ontology_demo', '0.1.1')
    assert manifest.get('schema_version') == '0.2'
    assert contract_file in files

    bad_layout = archive(
        changes={contract_file: 'schema_version: decision.v2\n'},
        manifest_changes={'schema_version': '0.2', 'solver_layout': 'unsupported.v9'},
    )
    bad_path = tmp_path / 'bad_v2.zip'
    bad_path.write_bytes(bad_layout)
    with pytest.raises(PackageError, match='solver_layout'):
        inspect_package(Store(tmp_path / 'hub'), bad_path, 'ontology_demo', '0.1.1')
