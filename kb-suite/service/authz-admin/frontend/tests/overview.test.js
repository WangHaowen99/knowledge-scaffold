import assert from 'node:assert/strict';
import test from 'node:test';
import { resourceNames } from '../src/enterprise/management.js';
import { accessIndex, accessPage, libraryScope } from '../src/enterprise/overview.js';
import { example } from './fixtures/enterprise.js';

const data = {
  ...example,
  kbs: [...example.kbs, { ...example.kbs[0], space_id: 'space_b', kb_id: 'dap_c', name: '项目档案' }],
};
const names = resourceNames(data);

test('organization and space scopes drop stale selections and keep the chosen managed spaces', () => {
  for (const scope of ['platform', 'tenant']) {
    assert.equal(libraryScope({ ...data, scope }).libraries.length, 4);
    assert.deepEqual(libraryScope({ ...data, scope }, { spaces: ['space_b'] }).libraries.map((k) => k.kb_id), ['dap_c']);
  }
  const limited = { ...data, scope: 'space', spaces: data.spaces.slice(0, 2) };
  assert.deepEqual(libraryScope(limited).spaceIds, ['dap_default']);
  assert.equal(libraryScope(limited, { spaces: ['space_b', 'dap_default'] }).libraries.length, 3);
  const reduced = { ...limited, spaces: [data.spaces[1]] };
  const after = libraryScope(reduced, { spaces: ['dap_default'], kb: 'dap_a' });
  assert.deepEqual(after.spaceIds, ['space_b']);
  assert.equal(after.library, undefined);
  assert.deepEqual(after.libraries.map((k) => k.kb_id), ['dap_c']);
  assert.equal(libraryScope({ ...reduced, spaces: [] }).libraries.length, 0);
});

test('one row per current member and library preserves overlapping group and direct snapshots', () => {
  const groups = data.groups.map((g) => ({ ...g, user_ids: [...g.user_ids, 'former', 'employee_0001'] }));
  const assignments = data.assignments.map((a) => a.subject_type === 'group' ? { ...a, actions: ['read'] } : a);
  const index = accessIndex({ ...data, groups, assignments }, data.kbs);
  const { rows, total } = accessPage(index, names, '', 1, 10);
  assert.equal(total, 6);
  assert.equal(rows.filter((r) => r.library.kb_id === 'dap_a').length, 4);
  assert.equal(rows.some((r) => r.user === 'former' || r.library.backend_id !== 'dap'), false);
  const member = accessPage(index, names, 'EMPLOYEE_0001', 1, 10);
  assert.equal(member.total, 2);
  assert.deepEqual(member.rows[0].actions, ['read']);
  assert.deepEqual(member.rows[0].grants.map((g) => g.source), ['admin', 'owner']);
  assert.equal(member.rows[1].grants[0].source, 'ownership');
  assert.equal(accessPage(index, names, '资料空间', 1, 10).total, 1);
  assert.equal(accessPage(index, names, '项目档案', 1, 10).total, 1);
  assert.deepEqual(accessIndex({ ...data, directory_warning: '不可用' }, data.kbs), []);
});

test('dynamic all-members grants paginate across libraries, preserving owners and excluding departed users', () => {
  const grant = { ...data.assignments[0], subject_type: 'all', subject_id: 'all' };
  const assignments = data.kbs.map(({ kb_id }) => ({ ...grant, kb_id }));
  const view = { ...data, assignments };
  const index = accessIndex(view, view.kbs);
  const first = accessPage(index, names, '', 1, 10);
  const second = accessPage(index, names, '', 2, 10);
  assert.equal(first.total, 15);
  assert.equal(second.rows.length, 5);
  assert.equal(first.rows[0].grants.length, 2);
  assert.equal(new Set([...first.rows, ...second.rows].map((r) => r.library.kb_id + '/' + r.user)).size, 15);
  const updated = accessIndex({ ...view, users: view.users.slice(1) }, view.kbs);
  assert.equal(accessPage(updated, names, '', 1, 10).total, 12);
  assert.equal(accessPage(updated, names, 'operator_a', 1, 10).total, 0);
});

test('combined DA and WeKnora access is searchable by backend, with OJW excluded', () => {
  const space = { space_id: 'wk_default', backend_id: 'weknora', name: '示例空间' };
  const view = {
    ...data, spaces: [...data.spaces, space],
    kbs: [...data.kbs, { ...data.kbs[0], ...space, kb_id: 'wk_a', name: '示例知识库' }],
    assignments: [...data.assignments, { ...data.assignments[0], kb_id: 'wk_a' }],
  };
  const index = accessIndex(view, libraryScope(view).libraries);
  const page = (term) => accessPage(index, resourceNames(view), term, 1, 20);
  assert.equal(page('').total, 8);
  assert.equal(page('WeKNORA').total, 2);
  assert.equal(page('DA').total, 6);
  assert.equal(page('OJW').total, 0);
  assert.deepEqual(page('weknora').rows[1].actions, ['read']);
});
