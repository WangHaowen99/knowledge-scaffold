// All requests, roles and memberships in this suite are synthetic.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import {
  actionLabels, assignmentBody, assignmentTargets, canEditRole, libraryAssignments, otherActions, revokeShareBody,
  roleBody, toggleAction,
} from '../src/enterprise/access.js';
import {
  ID_PATTERN, groupMembers, groupRoster, newResourceId, requestManagement, resourceNames,
} from '../src/enterprise/management.js';
import { policyBody, policyFor, shareableRoles } from '../src/enterprise/sharing.js';
import { example } from './fixtures/enterprise.js';

const names = resourceNames(example);
const [library, , ojw] = example.kbs;
const [parent] = example.policies;

test('dependents always include read, clearing it can leave an upload-only role', () => {
  for (const action of ['download', 'update', 'delete']) {
    const selected = toggleAction(['upload'], action, true);
    assert.ok(selected.includes('read') && selected.includes(action));
    assert.deepEqual(toggleAction(selected, 'read', false), ['upload']);
  }
  assert.deepEqual(toggleAction([], 'config', true), ['config']);
  assert.equal(actionLabels(['delete', 'config']), '删除资料、配置知识库');
});

test('copies have an independent organization identity, edits carry the original version', () => {
  const template = example.roles[0];
  const draft = { ...template, name: '  阅览者  ', scope: 'tenant', actions: ['upload'] };
  const fields = { name: '阅览者', scope: 'tenant', enabled: true, description: '', actions: ['upload'] };
  assert.deepEqual(roleBody(draft), fields);
  assert.deepEqual(roleBody(draft, template, true), { ...fields, copied_from: 'viewer' });
  assert.deepEqual(roleBody(draft, template), { ...fields, scope: 'platform', role_id: 'viewer', version: 1 });
  assert.equal(canEditRole('tenant', 'platform'), false);
  assert.equal(canEditRole('platform', 'platform'), true);
  assert.equal(canEditRole('space', 'tenant'), false);
});

test('admin can add a separate owner-share recipient; removed or out-of-library rows stay out', () => {
  const rows = libraryAssignments({
    ...example, assignments: [...example.assignments, { kb_id: library.kb_id, actions: [] },
      { kb_id: 'dap_b', actions: ['read'] }],
  }, library);
  assert.deepEqual(rows, example.assignments);
  const targets = assignmentTargets(example, library, rows, names);
  assert.deepEqual(targets.map((r) => r.subject_id), ['employee_0003', 'employee_0004', 'group_a', 'group_b', 'all']);
  assert.equal(targets[2].label, '评审组 · 授权组');
  assert.deepEqual(assignmentTargets({ ...example, directory_warning: '不可用' }, library, rows, names), []);
  assert.deepEqual(assignmentTargets(example, ojw, rows, names), []);
  assert.deepEqual(assignmentBody(library.kb_id, targets.at(-1), example.roles[3]), {
    kb_id: 'dap_a', subject_type: 'all', subject_id: 'all', role_id: 'custom', version: 2, remove: false,
  });
});

test('removing a historical admin snapshot leaves the independent share and group path', () => {
  const row = example.assignments[2];
  const fromOwner = { ...row, source: 'owner', actions: ['upload'] };
  assert.throws(() => assignmentBody(library.kb_id, fromOwner, null, true));
  assert.deepEqual(assignmentBody(library.kb_id, row, null, true), {
    kb_id: 'dap_a', subject_type: 'user', subject_id: 'employee_0002', role_id: 'custom', version: 1, remove: true,
  });
  const remaining = otherActions([...example.assignments, fromOwner], example.groups, row, row);
  assert.deepEqual(remaining, ['read', 'download', 'upload']);
});

test('revoke a share using its actual permissions and original sender, never the admin grant', () => {
  const grant = example.assignments[2];
  const share = { ...example.assignments[1], actions: ['read'] };
  assert.deepEqual(revokeShareBody(library.kb_id, share), {
    kb_id: 'dap_a', subject_type: 'group', subject_id: 'group_a', role_id: 'reader',
    version: 1, shared_by: 'operator_a', actions: ['read'],
  });
  assert.throws(() => revokeShareBody(library.kb_id, grant));
  assert.throws(() => revokeShareBody('dap_b', share));
  const direct = { ...share, subject_type: 'user', subject_id: grant.subject_id };
  assert.deepEqual(otherActions([grant, direct], [], direct, direct), grant.actions);
});

test('nested memberships are unique even through repeated paths', () => {
  const byId = new Map(example.groups.map((g) => [g.group_id, g]));
  byId.set('group_c', { group_ids: ['group_a', 'group_b'], user_ids: ['employee_0003'] });
  assert.equal(groupMembers(byId, 'group_c').size, 3);
  assert.match(newResourceId('group'), ID_PATTERN);
  assert.notEqual(newResourceId('space'), newResourceId('space'));
});

test('group roster lists only visible users, keeping both direct and nested sources', () => {
  const groups = new Map([
    ['root', { user_ids: ['sam', 'former'], group_ids: ['team', 'review'] }],
    ['team', { user_ids: ['kim'], group_ids: ['review'] }],
    ['review', { user_ids: ['sam', 'kim', 'former'], group_ids: ['root'] }],
  ]);
  const visible = new Set(['sam', 'kim', 'pat']);
  assert.deepEqual(groupRoster(groups, 'root', visible), [
    { user: 'sam', groups: ['root', 'review'] },
    { user: 'kim', groups: ['team', 'review'] },
  ]);
  assert.deepEqual(groupRoster(groups, 'missing', visible), []);
  assert.deepEqual(groupRoster(groups, 'root', new Set()), []);
});

test('sharing defaults closed, inherited rules intersect and null differs from an empty allowlist', () => {
  const id = 'space_b';
  assert.equal(policyFor([], id).effective.enabled, false);
  const inherited = policyFor([parent], id);
  assert.equal(inherited.inherited, true);
  assert.deepEqual(shareableRoles(example.roles, inherited.effective), example.roles.slice(0, 3));
  const top = { ...parent, role_ids: ['viewer', 'reader'] };
  const local = { ...parent, space_id: id, subjects: ['group', 'all'], actions: ['read', 'delete'] };
  const { effective } = policyFor([top, local], id);
  assert.deepEqual(effective.subjects, ['group']);
  assert.deepEqual(effective.actions, ['read']);
  assert.deepEqual(effective.role_ids, top.role_ids);
  assert.deepEqual(shareableRoles(example.roles, effective), [example.roles[0]]);
  assert.deepEqual(shareableRoles(example.roles, { ...effective, role_ids: [] }), []);
  assert.deepEqual(shareableRoles(example.roles, { ...effective, subjects: [] }), []);
  assert.deepEqual(policyBody(parent, false), { enabled: true, actions: parent.actions, subjects: parent.subjects, role_ids: null });
  assert.deepEqual(policyBody(local, true), { ...local, inherit: true });
});

test('policy preview, exact revision and empty command response use the existing POST transport', async (t) => {
  const previous = globalThis.window;
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });
  globalThis.window = { localStorage: { getItem: () => randomUUID() } };
  const draft = { ...policyBody(parent, false), tenant_id: 'tenant_a' };
  const mock = t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.method, 'POST');
    const body = JSON.parse(options.body);
    if (url.endsWith('/policy-preview')) {
      assert.deepEqual(body, draft);
      return Response.json({ revision: 'revision_a', impacts: [] });
    }
    assert.equal(url, './api/enterprise/policy');
    assert.deepEqual(body, { ...draft, revision: 'revision_a' });
    return new Response(null, { status: 204 });
  });
  const { revision } = await requestManagement('policy-preview', draft);
  assert.equal(await requestManagement('policy', { ...draft, revision }), null);
  mock.mock.mockImplementation(async () => Response.json({ impacts: [] }));
  await assert.rejects(requestManagement('policy-preview', draft), { status: 502 });
  await assert.rejects(requestManagement('lookup', { tenant_id: 'tenant_a' }), { status: 502 });
  mock.mock.mockImplementation(async () => Response.json({ detail: '请重新预览' }, { status: 409 }));
  await assert.rejects(requestManagement('policy', draft), { status: 409, message: '请重新预览' });
});
