// Synthetic library, recipients and role snapshots.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ownerShares, shareCandidates, shareRestriction, subjectLabel, type Assignment, type ShareInfo, type ShareRole } from '../src/sharing.ts';

const role: ShareRole = {
  role_id: 'review', name: '审阅', version: 2, actions: ['read', 'download'], scope: 'tenant', description: '', enabled: true,
};
const grant: Assignment = {
  kb_id: 'dap_demo', source: 'owner', actor_id: 'operator_a', subject_type: 'group', subject_id: 'review',
  role_id: role.role_id, role_name: '旧角色', actions: ['read'], version: 1,
};
const info: ShareInfo = {
  users: [{ user_id: 'operator_a' }, { user_id: 'review' }],
  groups: [{ group_id: 'review', name: '授权组' }], roles: [role],
  policy: { enabled: true, subjects: ['group', 'user'], actions: ['read', 'download', 'upload'], role_ids: null },
  assignments: [grant, { ...grant, source: 'admin', subject_type: 'user' }, { ...grant, kb_id: 'dap_other' },
    { ...grant, subject_type: 'all', subject_id: 'all', actions: [] }],
};

test('only active owner shares in this library are editable and retain their historical version and reduced actions', () => {
  assert.deepEqual(ownerShares(info, 'dap_demo'), [grant]);
  assert.equal(subjectLabel(info, grant), '授权组 · review');
  assert.deepEqual(shareCandidates(info, 'dap_demo', 'operator_a'), [
    { subject_type: 'user', subject_id: 'review' }, { subject_type: 'all', subject_id: 'all' },
  ]);
});

test('policy checks the whole role, exact identifier, subject scope and read dependencies', () => {
  const policy = info.policy;
  assert.equal(shareRestriction(policy, 'group', role), '');
  assert.match(shareRestriction({ ...policy, enabled: false }, 'user', role), /关闭/);
  assert.match(shareRestriction(policy, 'all', role), /组织全员/);
  assert.match(shareRestriction({ ...policy, actions: ['read'] }, 'user', role), /下载原件/);
  assert.match(shareRestriction(policy, 'user', role, ['read']), /本库不支持下载原件/);
  assert.match(shareRestriction(policy, 'group', { ...role, actions: ['download'] }), /需要阅读/);
  assert.equal(shareRestriction(policy, 'group', { ...role, actions: ['upload'] }), '');
  assert.match(shareRestriction({ ...policy, role_ids: [] }, 'group', role), /名单/);
  const limited = { ...policy, role_ids: [role.role_id] };
  assert.match(shareRestriction(limited, 'group', { ...role, role_id: 'copy' }), /名单/);
  assert.match(shareRestriction(limited, 'group', { ...role, enabled: false }), /停用/);
});
