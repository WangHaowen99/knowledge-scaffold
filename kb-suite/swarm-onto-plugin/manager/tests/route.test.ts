// node --test (Node 22.6+ runs TypeScript directly). Synthetic ids only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { connectorHash, packageHash, parseRoute } from '../src/logic/route.ts';

test('a package deep link opens package, version, tab and selection', () => {
  const r = parseRoute('#/packages/pkg_000000000001?ver=1.3.0&tab=ds&sel=%E8%A1%A5%E6%B0%B4%E6%B3%B5');
  assert.deepEqual(r, { page: 'package', pid: 'pkg_000000000001', ver: '1.3.0', tab: 'ds', sel: '补水泵', job: null });
});

test('empty and unknown hashes fall back to the package list and the overview', () => {
  assert.deepEqual(parseRoute(''), { page: 'package', pid: null, ver: null, tab: 'ov', sel: null, job: null });
  assert.equal(parseRoute('#/packages/p?tab=nope').page, 'package');
  assert.equal((parseRoute('#/packages/p?tab=nope') as { tab: string }).tab, 'ov');
  assert.equal((parseRoute('#/packages/p?tab=lineage') as { tab: string }).tab, 'l');
});

test('package hashes round-trip and leave out defaults', () => {
  const h = packageHash({ pid: 'pkg_1', ver: '1.3.1', tab: 'ds', sel: 'con_1', job: 'job_1' });
  assert.equal(h, '#/packages/pkg_1?ver=1.3.1&tab=ds&sel=con_1&job=job_1');
  assert.deepEqual(parseRoute(h), { page: 'package', pid: 'pkg_1', ver: '1.3.1', tab: 'ds', sel: 'con_1', job: 'job_1' });
  assert.equal(packageHash({ pid: 'pkg_1', tab: 'ov' }), '#/packages/pkg_1');
  assert.equal(packageHash({ pid: null }), '#/packages');
});

test('connector routes: new with context, or an existing connector', () => {
  const h = connectorHash({ type: 'neo4j', pkg: 'pkg_1', ver: '1.3.1', name: '管网图谱' });
  assert.deepEqual(parseRoute(h), { page: 'connector', id: null, type: 'neo4j', pkg: 'pkg_1', ver: '1.3.1', name: '管网图谱' });
  assert.deepEqual(parseRoute('#/connectors/con_000000000002'), { page: 'connector', id: 'con_000000000002', type: null, pkg: null, ver: null, name: null });
});
