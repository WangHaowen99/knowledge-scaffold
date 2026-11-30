import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { Mapping, MappingObject } from '../src/api/types.ts';
import {
  allConfigured, dsGroups, fanoutRows, issues, joinLabel, joinText, mapTables, objectBadge, statusSource, tableTags,
} from '../src/logic/mappingView.ts';

const pump: MappingObject = {
  key: '泵', connector_id: 'con_1', origin: 'chat', identity: '泵号',
  tables: [
    { name: 'spec', label: '规格表', role: 'primary' },
    { name: 'flow', label: '流量表', role: 'detail', join: { from: ['spec.station'], to: ['flow.station'], confidence: 0.64, status: 'pending', candidates: [{ from: ['spec.id'], to: ['flow.pno'], confidence: 0.58, label: '泵号' }] } },
  ],
  attributes: [
    { key: '泵号', table: 'spec', column: 'id', status: 'auto', confidence: 0.99 },
    { key: '额定', table: 'spec', column: 'rated', status: 'pending', confidence: 0.62, candidates: [{ table: 'spec', column: 'rated' }, { table: 'spec', column: 'max' }] },
  ],
};
const station: MappingObject = { key: '站', connector_id: 'con_1', tables: [{ name: 'st', role: 'primary' }], attributes: [{ key: '站号', table: 'st', column: 'station', status: 'auto' }] };
const center: MappingObject = { key: '中心', connector_id: 'con_1', tables: [{ name: 'dc', role: 'primary' }], attributes: [{ key: '名称', table: 'dc', column: 'name', status: 'auto' }, { key: '电话', table: null, column: null, status: 'missing' }] };
const tank: MappingObject = { key: '箱', connector_id: null, tables: [], attributes: [{ key: '容积', table: null, column: null, status: 'missing' }] };

function mapping(objects: MappingObject[]): Mapping {
  return {
    package_id: 'pkg_1', version: '1.0.0', rev: 1, draft: null,
    summary: { attributes: { mapped: 0, total: 0 }, objects: { configured: 0, total: objects.length } },
    objects, relations: [], graph: [], log: [],
  };
}

test('badges: not configured, pending, missing, skipped, all mapped', () => {
  assert.deepEqual(objectBadge(tank), { cls: 'bd0', text: '未配置' });
  assert.deepEqual(objectBadge(pump), { cls: 'bdw', text: '2 处待确认' });
  assert.deepEqual(objectBadge(center), { cls: 'bdx', text: '1 个没有字段' });
  const skipped = { ...center, attributes: [center.attributes[0], { ...center.attributes[1], status: 'skipped' as const }] };
  assert.deepEqual(objectBadge(skipped), { cls: 'bdo', text: '1 / 2 · 1 不接' });
  assert.deepEqual(objectBadge(station), { cls: 'bdo', text: '1 / 1' });
});

test('join keys are named by the attribute mapped to the key column, here or in another object', () => {
  const m = mapping([pump, station]);
  assert.equal(joinLabel(m, pump, { from: ['spec.id'] }), '泵号');
  assert.equal(joinLabel(m, pump, { from: ['spec.station'] }), '站号');
  assert.equal(joinLabel(m, pump, { from: ['spec.x'], label: '自带' }), '自带');
  assert.equal(joinText({ from: ['spec.id'], to: ['flow.pno'] }), 'id = pno');
});

test('issues list what AI was unsure about, and keep them once a person settled them', () => {
  const m = mapping([pump, station, center, tank]);
  assert.deepEqual(issues(m).map((i) => [i.text, i.score, i.done]), [
    ['泵 · 流量表用什么连', 'AI 0.64', false],
    ['泵 · 额定对哪个字段', 'AI 0.62', false],
    ['中心 · 电话', '库里没有', false],
  ]);
  const fixed = structuredClone(m);
  fixed.objects[0].tables[1].join = { from: ['spec.id'], to: ['flow.pno'], status: 'manual', label: '泵号', candidates: [{ from: ['spec.station'], to: ['flow.station'] }] };
  fixed.objects[0].attributes[1].status = 'confirmed';
  fixed.objects[2].attributes[1].status = 'skipped';
  assert.deepEqual(issues(fixed).map((i) => [i.done, i.doneText]), [[true, '改为泵号'], [true, '已确认'], [true, '不接数据']]);
  assert.equal(allConfigured(m), false);
  assert.equal(allConfigured(mapping([pump, station])), true);
});

test('left column: objects under their database, unconfigured ones under the first, graph and suggestions after', () => {
  const m = { ...mapping([pump, tank]), graph: [{ connector_id: 'con_g', items: [{ object: '网', target: '(:Pipe)', kind: 'node' }] }], suggestions: [{ kind: 'graph' as const, type: 'neo4j', name: '另一个图', reason: '连接关系' }] };
  const groups = dsGroups(m, [{ id: 'con_1', name: '运行库', type: 'postgresql', status: 'connected' }, { id: 'con_g', name: '管网', type: 'neo4j' }]);
  assert.deepEqual(groups.map((g) => [g.kind, g.name, g.typeLabel]), [['relational', '运行库', 'PostgreSQL'], ['graph', '管网', 'Neo4j'], ['suggestion', '另一个图', 'Neo4j']]);
  assert.deepEqual(groups[0].kind === 'relational' && groups[0].objects.map((o) => o.key), ['泵', '箱']);
});

test('table tags by first use; overview tables fill up from the schema', () => {
  const m = mapping([pump, station]);
  assert.deepEqual([...tableTags(m)], [['spec', 1], ['flow', 2], ['st', 3]]);
  const t = mapTables(m, { tables: [{ name: 'spec', columns: [] }, { name: 'extra', columns: [] }] }, 4);
  assert.deepEqual(t, [{ name: 'spec', used: true }, { name: 'flow', used: true }, { name: 'st', used: true }, { name: 'extra', used: false }]);
});

test('fan-out rows are the repeats of an identity value', () => {
  const r = { object: '泵', ok: false, row_count: 4, columns: [{ name: '泵号' }, { name: '量' }], problems: [{ kind: 'fanout' as const }],
    rows: [{ 泵号: 'A', 量: 1 }, { 泵号: 'A', 量: 2 }, { 泵号: 'B', 量: 3 }, { 泵号: 'B', 量: 4 }] };
  assert.deepEqual([...fanoutRows(r, '泵号')], [1, 3]);
  assert.equal(fanoutRows({ ...r, problems: [] }, '泵号').size, 0);
});

test('source labels: AI score or 人工', () => {
  assert.deepEqual(statusSource('auto', 0.97), { cls: 'ai', text: 'AI 0.97' });
  assert.deepEqual(statusSource('confirmed'), { cls: 'man', text: '人工' });
  assert.equal(statusSource('missing'), null);
});
