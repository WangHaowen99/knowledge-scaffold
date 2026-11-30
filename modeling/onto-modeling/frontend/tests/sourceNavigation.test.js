import assert from 'node:assert/strict';
import test from 'node:test';
import { findUpstreamSource, inheritedReportSource } from '../src/pages/studio/sourceNavigation.js';

// Synthetic routes and sources only.
const pid = 'project_alpha';
const path = 'research/report_demo.md';
const entry = 'ontology/rule/rule_a.md';
const report = 'research:report_demo';
const origin = `/p/${pid}/studio-table?entry=rule%3Arule_a`;
const item = { path, dependency: 'public', available: true, source: { version: '0.1.1' } };

test('inherited report and original material chips resolve before local navigation', async () => {
  const calls = [];
  const resource = { path: 'resource/others/source_demo.md' };
  const api = { upstreamMaterials: async (...args) => { calls.push(args); return { items: [item, resource] }; } };
  assert.equal(await findUpstreamSource(api, pid, entry, { type: 'heading', path, anchor: '合成小节' }), item);
  assert.equal(await findUpstreamSource(api, pid, entry, { type: 'source', path: resource.path }), resource);
  assert.deepEqual(calls, [[pid, entry], [pid, entry]]);
  assert.equal(await findUpstreamSource(api, pid, entry, { type: 'heading', path: 'ontology/rule/rule_b.md' }), null);
  assert.equal(await findUpstreamSource(api, pid, undefined, { type: 'heading', path }), null);
  assert.equal(calls.length, 2);
});

test('local source stays local and revoked upstream is never silently substituted', async () => {
  assert.equal(await findUpstreamSource({ upstreamMaterials: async () => ({ items: [] }) }, pid, entry,
    { type: 'heading', path }), null);
  const unavailable = { ...item, available: false, reason: '合成权限撤回' };
  assert.equal(await findUpstreamSource({ upstreamMaterials: async () => ({ items: [unavailable] }) }, pid, entry,
    { type: 'heading', path }), unavailable);
  const denied = Object.assign(new Error('合成无权访问'), { status: 403 });
  await assert.rejects(findUpstreamSource({ upstreamMaterials: async () => { throw denied; } }, pid, entry,
    { type: 'heading', path }), (error) => error === denied);
});

test('old report URL resolves the exact originating entry and fixed upstream report', async () => {
  const calls = [];
  const api = {
    studioEntry: async (...args) => { calls.push(['entry', ...args]); return { path: entry }; },
    upstreamMaterials: async (...args) => { calls.push(['sources', ...args]); return { items: [item] }; },
  };
  assert.deepEqual(await inheritedReportSource(api, pid, { report, section: '合成小节', from: origin }), { entry, item });
  assert.deepEqual(calls, [['entry', pid, 'rule:rule_a'], ['sources', pid, entry]]);
  assert.equal(await inheritedReportSource(api, pid, { report: 'research:local_demo', section: '合成小节', from: origin }), null);
  const check = { ...item, path: 'reports/check_demo.md' };
  api.upstreamMaterials = async () => ({ items: [check] });
  assert.deepEqual(await inheritedReportSource(api, pid, { report: 'check_demo', section: '合成小节', from: `#${origin}` }), { entry, item: check });
});

test('old report recovery ignores absent, malformed, foreign-project and unrelated origins', async () => {
  const api = { studioEntry: async () => { throw Error('must not request unrelated entry'); } };
  for (const from of ['', '/p/project_beta/studio-table?entry=rule%3Arule_a', '/p/project_alpha/reports?entry=rule%3Arule_a',
    '/p/project_alpha/studio-table', '/p/%zz/studio-table?entry=rule%3Arule_a']) {
    assert.equal(await inheritedReportSource(api, pid, { report, section: '合成小节', from }), null);
  }
  assert.equal(await inheritedReportSource(api, pid, { report, from: origin }), null);
});

test('old report recovery propagates access failure for visible error handling', async () => {
  const denied = Object.assign(new Error('合成权限撤回'), { status: 403 });
  await assert.rejects(inheritedReportSource({ studioEntry: async () => { throw denied; } }, pid,
    { report, section: '合成小节', from: origin }), (error) => error === denied);
});
