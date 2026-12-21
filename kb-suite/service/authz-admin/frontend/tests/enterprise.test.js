// Synthetic Manager storage and management responses. No network or real session.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import {
  canManageOrganization, candidates, excludedSubgroups, grantBody, grantsFor, groupOptions,
  creationBackends, requestManagement, resourceNames, scopeRoles, spaceLabel, spacePolicy,
} from '../src/enterprise/management.js';

test('read the latest Manager session, restrict its destination and stop after logout', async (t) => {
  const originalWindow = globalThis.window;
  t.after(() => {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  });
  let active = randomUUID();
  globalThis.window = {
    localStorage: {
      getItem(key) {
        assert.equal(key, 'openjiuwen_access_token');
        return active;
      },
    },
  };
  const request = t.mock.method(globalThis, 'fetch', async (url, opts) => {
    assert.equal(url, './api/enterprise/overview');
    assert.equal(opts.method, 'POST');
    assert.equal(opts.mode, 'same-origin');
    assert.equal(opts.redirect, 'error');
    assert.ok(opts.headers.Authorization === `Bearer ${active}`);
    assert.equal(opts.headers['X-Admin-Request'], '1');
    assert.deepEqual(JSON.parse(opts.body), { tenant_id: 'tenant_a' });
    return Response.json({ tenants: [{ tenant_id: 'tenant_a' }], tenant_id: 'tenant_a' });
  });
  const load = () => requestManagement('overview', { tenant_id: 'tenant_a' });
  const legacy = await load();
  assert.deepEqual(legacy.groups, []);
  assert.deepEqual(legacy.documents, []);
  active = randomUUID();
  await load();
  active = null;
  await assert.rejects(load, { status: 401 });
  assert.equal(request.mock.callCount(), 2);
});

test('only platform can assign organizations and OJW spaces cannot be assigned', () => {
  const native = [{ space_id: 'space_b', backend_id: 'ojw' }];
  const mixed = [...native, { space_id: 'space_a', backend_id: 'dap' }];
  assert.deepEqual(scopeRoles('platform', mixed), ['tenant', 'space']);
  assert.deepEqual(scopeRoles('tenant', mixed), ['space']);
  assert.deepEqual(scopeRoles('space', mixed), []);
  assert.deepEqual(scopeRoles('platform', native), ['tenant']);
  assert.deepEqual(scopeRoles('tenant', native), []);
});

test('member choices exclude the owner and current readers', () => {
  const users = ['operator_a', 'employee_0001', 'employee_0002'].map((user_id) => ({ user_id }));
  assert.deepEqual(candidates(users, ['operator_a', 'employee_0002']), [
    { value: 'employee_0001', label: 'employee_0001' },
  ]);
});

test('only organization managers can create spaces or edit nested knowledge groups', () => {
  for (const scope of ['tenant', 'platform']) assert.equal(canManageOrganization(scope), true);
  for (const scope of ['space', undefined]) assert.equal(canManageOrganization(scope), false);
  const groups = [
    { group_id: 'a', group_ids: ['b'] }, { group_id: 'b', group_ids: ['c'] },
    { group_id: 'c', group_ids: [] }, { group_id: 'd', name: '示例组', group_ids: [] },
  ];
  assert.deepEqual(groupOptions(groups, excludedSubgroups(groups, 'c')), [
    { value: 'd', label: '示例组 · d' },
  ]);
  assert.equal(groupOptions(groups, excludedSubgroups(groups, undefined)).length, 4);
});

test('full space replacements clear hidden recipients when switching to all members', () => {
  const selected = {
    space_id: 'dap_default', name: '示例空间', create_all: false,
    create_users: ['employee_0001'], create_groups: ['group_a'],
  };
  assert.deepEqual(spacePolicy({ ...selected, backend_id: 'dap' }), selected);
  assert.deepEqual(spacePolicy({ ...selected, create_all: true }), {
    ...selected, create_all: true, create_users: [], create_groups: [],
  });
});

test('user and group grants retain the exact direct resource, subject and role', () => {
  const library = { kb_id: 'dap_1', user_id: 'employee_0001', role: 'viewer' };
  const doc = { kb_id: 'dap_1', group_id: 'group_a', doc_id: 'dap_doc', role: 'reader' };
  const grants = [library, doc, { ...doc, kb_id: 'dap_2' }, { ...library, doc_id: 'dap_other' }];
  assert.deepEqual(grantsFor(grants, 'dap_1'), [library]);
  assert.deepEqual(grantsFor(grants, 'dap_1', 'dap_doc'), [doc]);
  assert.deepEqual(grantBody('dap_1', null, { ...library, group_id: null }, false), { ...library, remove: false });
  assert.deepEqual(grantBody('dap_1', 'dap_doc', { ...doc, user_id: null }, true), { ...doc, remove: true });
});

test('managed backends respect deployment choices and default space labels', () => {
  assert.deepEqual(creationBackends([]), ['dap']);
  assert.deepEqual(creationBackends(['ojw']), []);
  assert.deepEqual(creationBackends(['weknora', 'ojw']), ['weknora']);
  assert.deepEqual(creationBackends(['dap', 'weknora', 'ojw']), ['dap', 'weknora']);
  const spaces = [
    { space_id: 'dap_default', backend_id: 'dap' }, { space_id: 'wk_default', backend_id: 'weknora' },
    { space_id: 'ojw_default', backend_id: 'ojw' },
  ];
  const names = resourceNames({ spaces, users: [], groups: [], kbs: [], tenants: [] });
  assert.deepEqual(spaces.map((s) => spaceLabel(s, names)), ['默认空间 · DA', 'WeKnora 默认空间 · WeKnora', '只读空间 · OJW-Knora']);
  assert.deepEqual(scopeRoles('tenant', [spaces[1]]), ['space']);
});
