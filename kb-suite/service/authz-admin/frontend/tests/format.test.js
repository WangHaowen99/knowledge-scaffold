import assert from 'node:assert/strict';
import test from 'node:test';
import {
  MODE_LABELS,
  buildStateNameMaps,
  classifyGrant,
  countAccessByCategory,
  findCoveringAgentShares,
  formatAuditSummary,
  formatExplainStep,
  formatShortTime,
  formatSyncSummary,
  formatTime,
  groupKbsByWorkspace,
  groupMatrixByWorkspace,
  isSyncOk,
  labelGrantRole,
  labelMemberRole,
  labelMemberStatus,
  labelPermission,
  labelSharePermission,
  mergeAccessPrincipals,
  resolveUserWorkspaceRoles,
} from '../src/lib/format.js';

test('WeKnora-aligned Chinese terminology labels', () => {
  assert.equal(labelMemberRole('owner'), '所有者');
  assert.equal(labelMemberRole('admin'), '管理员');
  assert.equal(labelMemberRole('contributor'), '编辑');
  assert.equal(labelMemberRole('viewer'), '访客');

  assert.equal(labelSharePermission('viewer'), '只读');
  assert.equal(labelSharePermission('editor'), '编辑');
  assert.equal(labelSharePermission('admin'), '管理员');

  assert.equal(labelPermission('kb.meta'), '元信息');
  assert.equal(labelPermission('kb.view'), '查看');
  assert.equal(labelPermission('kb.retrieve'), '检索');
  assert.equal(labelPermission('kb.export'), '下载');
  assert.equal(labelPermission('kb.write'), '写');
  assert.equal(labelPermission('kb.configure'), '改配置');
  assert.equal(labelPermission('kb.delete'), '删除');
  assert.equal(labelPermission('kb.grant'), '共享');

  assert.equal(labelGrantRole('wk_editor'), '编辑（工作空间角色）');
  assert.equal(labelGrantRole('wk_share_editor'), '编辑（库共享）');
  assert.equal(labelGrantRole('wk_creator'), '创建者（库创建者）');
  assert.equal(
    labelGrantRole('owner', '所有者', { role: 'owner', resource_type: 'space', via: 'space_inherited' }),
    '所有者（工作空间角色）',
  );
  assert.equal(
    labelGrantRole('wk_share_viewer', '只读', {
      role: 'wk_share_viewer',
      subject_type: 'group',
      subject_id: 'ext:wk/o_sp1/viewer',
    }),
    '只读（共享智能体）',
  );
  assert.equal(
    labelGrantRole('wk_share_viewer', '只读', {
      role: 'wk_share_viewer',
      subject_type: 'group',
      subject_id: 'ext:wk/o_sp1/s100/viewer',
    }),
    '只读（库共享）',
  );
  assert.equal(MODE_LABELS.enforce, 'enforce（拦截）');
  assert.equal(MODE_LABELS.shadow, 'shadow（只记录）');
});

test('labelMemberStatus collapses active and status into a single tag', () => {
  assert.deepEqual(labelMemberStatus({ active: true, status: 'active' }), { text: '启用', color: 'success' });
  assert.deepEqual(labelMemberStatus({ active: false, status: 'active' }), { text: '停用', color: 'default' });
  assert.deepEqual(labelMemberStatus({ active: true, status: 'disabled' }), { text: '停用', color: 'default' });
});

test('isSyncOk and formatSyncSummary parse real runner.py payload', () => {
  const payload = {
    started_at: '2026-12-01T10:00:00Z',
    finished_at: '2026-12-01T10:00:01Z',
    duration_ms: 142,
    deltas: {
      resources: { added: 0, updated: 0, deleted: 0 },
      identity: { added: 1, updated: 0, deleted: 0 },
      grants: { added: 2, updated: 1, deleted: 0 },
    },
    comparison: { total: 6, matched: 6, differences: 0, examples: [] },
    error: null,
  };
  assert.equal(isSyncOk(payload), true);
  assert.equal(isSyncOk({ ...payload, error: { stage: 'grants', reason: 'timeout' } }), false);
  assert.equal(isSyncOk(null), null);

  const text = formatSyncSummary(payload);
  assert.match(text, /耗时 142ms/);
  assert.match(text, /授权 \+2 \/ ~1 \/ -0/);
  assert.match(text, /自检 6\/6（差异 0）/);
});

test('formatExplainStep translates Chinese labels from name map', () => {
  const names = {
    users: { 'ext:wk/u1': '王五 (wang@example.com)' },
    workspaces: { wk_t1: '研发空间' },
    kbs: { wk_kb1: '架构文档库' },
  };
  const stepLink = formatExplainStep({ kind: 'link', id: 'ext:wk/u1', method: 'email_auto' }, names);
  assert.match(stepLink.title, /王五/);
  assert.match(stepLink.description, /邮箱自动关联/);

  const stepTarget = formatExplainStep({ kind: 'target', type: 'kb', id: 'wk_kb1' }, names);
  assert.match(stepTarget.title, /架构文档库/);
});

test('mergeAccessPrincipals merges linked platform and WeKnora accounts and multiple grants', () => {
  const merged = mergeAccessPrincipals(
    [
      {
        type: 'user',
        id: 'alice',
        display_name: 'alice',
        source: 'platform',
        grants: [
          {
            grant_id: 'g1',
            role: 'wk_editor',
            role_name: '编辑',
            via: 'space_inherited',
            resource_type: 'space',
            resource_id: 'wk_t1',
            permissions: ['kb.view', 'kb.meta'],
          },
        ],
      },
      {
        type: 'user',
        id: 'ext:wk/u_alice',
        display_name: 'Alice WK',
        source: 'wk',
        grants: [
          {
            grant_id: 'g1',
            role: 'wk_editor',
            role_name: '编辑',
            via: 'space_inherited',
            resource_type: 'space',
            resource_id: 'wk_t1',
            permissions: ['kb.view', 'kb.meta'],
          },
          {
            grant_id: 'g2',
            role: 'wk_share_editor',
            role_name: '编辑',
            via: 'direct',
            resource_type: 'kb',
            resource_id: 'wk_kb1',
            permissions: ['kb.write', 'kb.export'],
          },
        ],
      },
    ],
    [{ platform_user: 'alice', external_user: 'ext:wk/u_alice' }],
    {
      workspaces: { wk_t1: '研发工作空间' },
      sharedSpaces: { sp1: '跨部门共享空间' },
      kbShares: [{ space_id: 'sp1', permission: 'editor' }],
    },
  );
  assert.equal(merged.length, 1);
  assert.equal(merged[0].displayLabel, 'Alice WK（WeKnora）↔ alice（平台）');
  assert.deepEqual(merged[0].roleLabels, ['编辑（工作空间角色）', '编辑（库共享）']);
  assert.deepEqual(merged[0].permissions, ['kb.meta', 'kb.view', 'kb.export', 'kb.write']);
  assert.equal(merged[0].grants.length, 2);
  assert.match(merged[0].grants[0].sourceText, /研发工作空间/);
  assert.match(merged[0].grants[1].sourceText, /跨部门共享空间/);
});

test('mergeAccessPrincipals classifies space owner, kb share, and agent share accurately', () => {
  const merged = mergeAccessPrincipals(
    [
      {
        type: 'user',
        id: 'ext:wk/u_owner',
        display_name: 'Owner WK',
        source: 'wk',
        grants: [
          {
            grant_id: 'g_owner',
            subject_type: 'group',
            subject_id: 'ext:wk/t1/owner',
            role: 'owner',
            role_name: '所有者',
            via: 'space_inherited',
            resource_type: 'space',
            resource_id: 'wk_t1',
            permissions: ['kb.view', 'kb.delete'],
          },
        ],
      },
      {
        type: 'user',
        id: 'ext:wk/u_agent_user',
        display_name: 'Agent User',
        source: 'wk',
        grants: [
          {
            grant_id: 'g_agent_share',
            subject_type: 'group',
            subject_id: 'ext:wk/o_sp1/viewer',
            role: 'wk_share_viewer',
            role_name: '共享空间只读',
            via: 'direct',
            resource_type: 'kb',
            resource_id: 'wk_kb1',
            permissions: ['kb.meta', 'kb.retrieve', 'kb.view'],
          },
        ],
      },
    ],
    [],
    {
      workspaces: { wk_t1: '研发工作空间' },
      sharedSpaces: { _sp1: '跨部门共享空间' },
      kbShares: [],
    },
  );
  const byId = Object.fromEntries(merged.map((m) => [m.externalUsers[0].id, m]));
  assert.deepEqual(byId['ext:wk/u_owner'].roleLabels, ['所有者（工作空间角色）']);
  assert.equal(byId['ext:wk/u_owner'].grants[0].sourceText, '从工作空间「研发工作空间」继承');
  assert.deepEqual(byId['ext:wk/u_agent_user'].roleLabels, ['只读（共享智能体）']);
  assert.equal(byId['ext:wk/u_agent_user'].grants[0].sourceText, '经共享空间「跨部门共享空间」的共享智能体');
});

test('formatAuditSummary prefers detail names, falls back to state map, then ID', () => {
  const names = buildStateNameMaps({
    workspaces: [{ id: '10', authz_id: 'wk_t10', name: 'authzfx-l' }],
    users: [{ id: 'u1', authz_id: 'ext:wk/u1', username: 'authzfx-u-sun' }],
    kbs: [{ id: 'kb1', authz_id: 'wk_kb1', name: 'authzfx-f-selected' }],
    shared_spaces: [{ id: 'sp1', name: 'authzfx-h' }],
  });

  // 1. Names stored directly in detail (readable even without state)
  assert.equal(
    formatAuditSummary({
      operation: 'weknora.member.remove',
      detail: {
        workspace_id: '10',
        workspace_name: 'authzfx-l',
        user_id: 'u1',
        user_name: 'authzfx-u-sun',
        before: { role: 'viewer' },
        after: null,
      },
    }),
    '从 authzfx-l 移出 authzfx-u-sun（原角色：访客）',
  );
  assert.equal(
    formatAuditSummary({
      operation: 'weknora.kb_share.add',
      detail: {
        kb_id: 'kb1',
        kb_name: 'authzfx-f-selected',
        space_id: 'sp1',
        space_name: 'authzfx-h',
        after: { space_id: 'sp1', permission: 'viewer' },
      },
    }),
    '把 authzfx-f-selected 共享到 authzfx-h，权限：只读',
  );

  // 2. Legacy audit record without names in detail -> resolved from state map
  assert.equal(
    formatAuditSummary(
      {
        operation: 'weknora.member.role',
        detail: { workspace_id: '10', user_id: 'u1', before: { role: 'viewer' }, after: { role: 'contributor' } },
      },
      names,
    ),
    '把 authzfx-l 中 authzfx-u-sun 的角色从访客改为编辑',
  );

  // 3. Fallback to IDs when neither detail nor state has the name
  assert.equal(
    formatAuditSummary({
      operation: 'weknora.kb_share.add',
      detail: { kb_id: 'kb-missing', after: { space_id: 'sp-missing', permission: 'viewer' } },
    }),
    '把 kb-missing 共享到 sp-missing，权限：只读',
  );
});

test('formatTime and formatShortTime handle valid, empty, and invalid timestamps', () => {
  assert.equal(formatTime(null), '-');
  assert.equal(formatTime('not-a-date'), 'not-a-date');
  assert.match(formatTime('2026-12-01T10:05:09Z'), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  assert.match(formatShortTime('2026-12-01T10:05:09Z'), /^\d{2}:\d{2}:\d{2}$/);
});

test('groupMatrixByWorkspace groups by workspace_id, resolves roles, and orders member workspaces first', () => {
  const state = {
    workspaces: [
      {
        id: '10',
        name: '产品空间',
        members: [{ user_id: 'u1', authz_user_id: 'ext:wk/u1', role: 'contributor' }],
      },
      {
        id: '20',
        name: '安全空间',
        members: [],
      },
      {
        id: '30',
        name: '研发空间',
        members: [],
      },
    ],
  };
  const links = [{ platform_user: 'alice', external_user: 'ext:wk/u1' }];
  const roles = resolveUserWorkspaceRoles('alice', state, links);
  assert.deepEqual(roles, { '10': 'contributor' });

  const rows = [
    { kb_id: 'k3', kb_authz_id: 'wk_k3', kb_name: '运维手册', workspace_id: '30', decisions: { 'kb.view': false } },
    { kb_id: 'k2', kb_authz_id: 'wk_k2', kb_name: '架构规范', workspace_id: '20', decisions: { 'kb.view': true } },
    { kb_id: 'k1b', kb_authz_id: 'wk_k1b', kb_name: '需求B', workspace_id: '10', decisions: { 'kb.view': true } },
    { kb_id: 'k1a', kb_authz_id: 'wk_k1a', kb_name: '需求A', workspace_id: '10', decisions: { 'kb.view': true } },
  ];

  const groups = groupMatrixByWorkspace(rows, { workspaces: state.workspaces, workspaceRoles: roles });
  assert.deepEqual(
    groups.map((g) => ({
      workspaceId: g.workspaceId,
      workspaceName: g.workspaceName,
      roleStatus: g.roleStatus,
      kbs: g.rows.map((r) => r.kb_name),
    })),
    [
      { workspaceId: '10', workspaceName: '产品空间', roleStatus: '编辑', kbs: ['需求A', '需求B'] },
      { workspaceId: '20', workspaceName: '安全空间', roleStatus: '不是成员，经共享空间访问', kbs: ['架构规范'] },
      { workspaceId: '30', workspaceName: '研发空间', roleStatus: '不是成员', kbs: ['运维手册'] },
    ],
  );
});

test('groupKbsByWorkspace groups strictly by workspace_id and sorts groups and kbs by name', () => {
  const workspaces = [
    { id: '2', name: 'B空间' },
    { id: '1', name: 'A空间' },
  ];
  const kbs = [
    { id: 'kb3', name: '文档Z', workspace_id: '2' },
    { id: 'kb2', name: '文档B', workspace_id: '1' },
    { id: 'kb1', name: '文档A', workspace_id: '1' },
  ];
  const groups = groupKbsByWorkspace(kbs, workspaces);
  assert.deepEqual(
    groups.map((g) => ({ id: g.workspaceId, name: g.workspaceName, kbs: g.kbs.map((k) => k.name) })),
    [
      { id: '1', name: 'A空间', kbs: ['文档A', '文档B'] },
      { id: '2', name: 'B空间', kbs: ['文档Z'] },
    ],
  );
});

test('classifyGrant, countAccessByCategory, and findCoveringAgentShares cover all four permission source types', () => {
  assert.equal(classifyGrant({ role: 'wk_editor', resource_type: 'space', via: 'space_inherited' })?.kind, 'workspace_role');
  assert.equal(classifyGrant({ role: 'owner', resource_type: 'space', via: 'space_inherited' })?.kind, 'workspace_role');
  assert.equal(classifyGrant({ role: 'wk_creator', resource_type: 'kb', via: 'direct' })?.kind, 'kb_creator');
  assert.equal(
    classifyGrant({ role: 'wk_share_editor', subject_type: 'group', subject_id: 'ext:wk/o_sp1/s1/editor' })?.kind,
    'kb_share',
  );
  assert.equal(
    classifyGrant({ role: 'wk_share_viewer', subject_type: 'group', subject_id: 'ext:wk/o_sp1/viewer' })?.kind,
    'agent_share',
  );

  const merged = mergeAccessPrincipals(
    [
      {
        type: 'user',
        id: 'ext:wk/u1',
        source: 'wk',
        grants: [
          { grant_id: 'g1', role: 'wk_editor', resource_type: 'space', resource_id: 'wk_t1', via: 'space_inherited', permissions: ['kb.view'] },
          { grant_id: 'g2', role: 'wk_creator', resource_type: 'kb', resource_id: 'wk_kb1', via: 'direct', permissions: ['kb.write'] },
        ],
      },
      {
        type: 'user',
        id: 'ext:wk/u2',
        source: 'wk',
        grants: [
          { grant_id: 'g3', role: 'wk_share_editor', subject_type: 'group', subject_id: 'ext:wk/o_sp1/s1/editor', resource_type: 'kb', resource_id: 'wk_kb1', via: 'direct', permissions: ['kb.view'] },
        ],
      },
      {
        type: 'user',
        id: 'ext:wk/u3',
        source: 'wk',
        grants: [
          { grant_id: 'g4', role: 'wk_share_viewer', subject_type: 'group', subject_id: 'ext:wk/o_sp1/viewer', resource_type: 'kb', resource_id: 'wk_kb1', via: 'direct', permissions: ['kb.view'] },
        ],
      },
    ],
    [],
    {},
  );
  assert.deepEqual(countAccessByCategory(merged), {
    workspace_role: 1,
    kb_creator: 1,
    kb_share: 1,
    agent_share: 1,
  });

  const kb = { id: 'kb-target', workspace_id: '100' };
  const agentShares = [
    { id: 'as1', agent_id: 'a1', source_workspace_id: '100', kb_selection_mode: 'all', knowledge_bases: [] },
    { id: 'as2', agent_id: 'a2', source_workspace_id: '100', kb_selection_mode: 'selected', knowledge_bases: ['kb-target'] },
    { id: 'as3', agent_id: 'a3', source_workspace_id: '100', kb_selection_mode: 'selected', knowledge_bases: ['kb-other'] },
    { id: 'as4', agent_id: 'a4', source_workspace_id: '200', kb_selection_mode: 'all', knowledge_bases: [] },
  ];
  assert.deepEqual(
    findCoveringAgentShares(kb, agentShares).map((s) => s.id),
    ['as1', 'as2'],
  );
});
