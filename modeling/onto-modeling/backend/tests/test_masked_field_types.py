"""数据源脱敏类型证据：仅使用本地构造的合成库表和金额。"""

import importlib
import json
from pathlib import Path

import pytest

from app.connector_gateway.source.render import Collected, render
from tests.test_field_semantics import object_doc, put


@pytest.fixture
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'assets/workspace-toolkit/scripts'))
    return importlib.import_module('field_semantics'), importlib.import_module('table_profile')


def datasource(root, source_type='integer', values=(10, 20), masked=True):
    collected = Collected(tables=[{'name': 'items', 'columns': [
        {'name': 'item_id', 'type': 'integer', 'key': 'pk'},
        {'name': 'amount' if masked else 'quantity', 'type': source_type},
    ], 'rows': [[index + 1, value] for index, value in enumerate(values)]}])
    text, _, _ = render(collected, 'synthetic-mask-salt')
    put(root, 'resource/synthetic.datasource', '{}')
    put(root, 'resource/text/synthetic.datasource.md', text)
    put(root, 'resource/materials.json', json.dumps({'resource/synthetic.datasource': {'purpose': 'schema'}}))
    field = 'amount' if masked else 'quantity'
    put(root, 'ontology/object/物品.md', object_doc([
        '| 编号 | item_id | 合成编号 | 是 | 整数 | 无 | 无 |',
        f'| 数量 | {field} | 合成数量 | 否 | 整数 | 无 | 无 |',
    ]))
    return root / 'resource/synthetic.datasource', field


def test_masked_numeric_source_keeps_integer_type_through_full_report(scripts, tmp_path):
    semantics, profiles = scripts
    path, field = datasource(tmp_path)
    column = profiles.read_profiles(path)['items']['columns'][field]
    assert column.get('masked') is True
    assert column['source_type'] == '整数'
    assert column['inferred'] == '整数'
    assert semantics.assess_type('整数', '', False, column)[1] == '一致'
    report, code = semantics.types_report(tmp_path)
    item = next(row for row in report['items'] if row['field'] == field)
    assert code == 0 and item['verdict'] == '一致', report
    assert '脱敏' in item['reason']


def test_masked_samples_without_source_type_cannot_establish_a_conflict(scripts, tmp_path):
    semantics, profiles = scripts
    path, field = datasource(tmp_path, source_type='unrecognized_type')
    column = profiles.read_profiles(path)['items']['columns'][field]
    assert semantics.assess_type('整数', '', False, column)[1] == '未验证'
    assert column['inferred'] == ''


@pytest.mark.parametrize('raw_type, expected', [
    ('int4', '整数'), ('bigint unsigned', '整数'), ('numeric(12,2)', '小数'),
    ('double precision', '小数'), ('character varying(80)', '字符串'),
    ('integer[]', ''), ('custom_type', ''), ('', ''),
])
def test_source_type_normalization_is_conservative(scripts, raw_type, expected):
    semantics, _ = scripts
    assert semantics.source_column_type(raw_type) == expected


def test_masked_identity_uses_source_type_without_claiming_sample_validation(scripts, tmp_path):
    semantics, profiles = scripts
    path, _ = datasource(tmp_path)
    column = profiles.read_profiles(path)['items']['columns']['item_id']
    assert column['masked']
    assert semantics.assess_type('整数', '', True, column)[1] == '一致'
    assert semantics.assess_type('字符串', '', True, column)[1] == '一致'
    assert semantics.assess_type('字符串', '', False, column)[1] == '待确认'
    assert semantics.assess_type('布尔', '', False, column)[1] == '待确认'
    assert semantics.assess_type('对象引用', '', True, column)[1] == '未验证'
    assert semantics.identity_mixing({**column, 'kinds': {'integer': 1, 'text': 1}}) == ''


def test_unmasked_bad_text_still_conflicts_with_integer(scripts, tmp_path):
    semantics, profiles = scripts
    path, field = datasource(tmp_path, values=('bad', 'bad'), masked=False)
    column = profiles.read_profiles(path)['items']['columns'][field]
    assert semantics.assess_type('整数', '', False, column)[1] == '冲突'


def test_masked_decimal_source_does_not_validate_an_integer_declaration(scripts, tmp_path):
    semantics, profiles = scripts
    path, field = datasource(tmp_path, source_type='numeric(12,2)', values=(10.5, 20.5))
    column = profiles.read_profiles(path)['items']['columns'][field]
    assert semantics.assess_type('整数', '', False, column)[1] == '冲突'
    assert semantics.assess_type('小数', '', False, column)[1] == '一致'


def test_interval_text_in_an_ordinary_csv_is_not_treated_as_masking(scripts, tmp_path):
    semantics, profiles = scripts
    path = put(tmp_path, 'resource/items.csv', 'quantity\n"[10,100)"\n')
    column = profiles.read_profiles(path)['items']['columns']['quantity']
    assert semantics.assess_type('整数', '', False, column)[1] == '冲突'


def test_source_facts_in_excel_text_do_not_exempt_real_type_conflicts(scripts, tmp_path):
    semantics, profiles = scripts
    path, field = datasource(tmp_path)
    text = (tmp_path / 'resource/text/synthetic.datasource.md').read_text(encoding='utf-8')
    excel = put(tmp_path, 'resource/synthetic.xlsx', '')
    put(tmp_path, 'resource/text/synthetic.xlsx.md', text)
    column = profiles.read_profiles(excel)['items']['columns'][field]
    assert not column.get('masked')
    assert semantics.assess_type('整数', '', False, column)[1] == '冲突'
