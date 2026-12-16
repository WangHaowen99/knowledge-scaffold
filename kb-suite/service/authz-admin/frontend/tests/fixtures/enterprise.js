// Synthetic organizations, accounts, resources and audit events for UI tests only.
const users = ['operator_a', 'employee_0001', 'employee_0002', 'employee_0003', 'employee_0004']
  .map((user_id) => ({ user_id }));
const roles = [
  ['viewer', '阅览者', ['read']], ['reader', '下载者', ['read', 'download']],
  ['contributor', '协作者', ['read', 'upload']], ['custom', '资料编辑', ['read', 'upload', 'update']],
].map(([role_id, name, actions]) => ({
  role_id, name, actions, description: '', scope: role_id === 'custom' ? 'tenant' : 'platform',
  enabled: true, copied_from: null, version: role_id === 'custom' ? 2 : 1, usage_count: 1,
}));
const assignments = [
  ['admin', 'user', 'employee_0001', 0],
  ['owner', 'group', 'group_a', 1],
  ['admin', 'user', 'employee_0002', 3],
  ['owner', 'user', 'employee_0003', 2],
].map(([source, subject_type, subject_id, index]) => {
  const role = roles[index];
  return {
    source, subject_type, subject_id, kb_id: 'dap_a', role_id: role.role_id, role_name: role.name,
    version: 1, actions: role.actions, actor_id: source === 'admin' ? 'employee_0004' : 'operator_a',
  };
});
export const example = {
  tenant_id: 'tenant_a', tenants: [{ tenant_id: 'tenant_a' }], scope: 'platform',
  users, roles, assignments, policies: [{
    space_id: null, enabled: true, actions: ['read', 'download', 'upload'], subjects: ['user', 'group'], role_ids: null,
  }],
  spaces: [
    { space_id: 'dap_default', backend_id: 'dap', name: '默认空间', create_all: true, create_users: [], create_groups: [] },
    { space_id: 'space_b', backend_id: 'dap', name: '资料空间', create_all: false,
      create_users: ['employee_0001'], create_groups: ['group_b'] },
    { space_id: 'ojw_default', backend_id: 'ojw', name: 'ojw_default', create_all: false, create_users: [], create_groups: [] },
  ],
  scopes: [
    { user_id: 'employee_0002', role: 'tenant', space_id: null },
    { user_id: 'employee_0004', role: 'space', space_id: 'dap_default' },
  ],
  kbs: [
    { kb_id: 'dap_a', backend_id: 'dap', owner: 'operator_a', space_id: 'dap_default', name: '示例资料库' },
    { kb_id: 'dap_b', backend_id: 'dap', owner: 'employee_0001', space_id: 'dap_default', name: '第二个库' },
    { kb_id: 'ojw_a', backend_id: 'ojw', owner: 'employee_0001', space_id: 'ojw_default', name: '只读知识库' },
  ],
  groups: [
    { group_id: 'group_a', name: '评审组', user_ids: ['employee_0001'], group_ids: ['group_b'] },
    { group_id: 'group_b', name: '资料组', user_ids: ['employee_0002', 'employee_0003'], group_ids: [] },
  ],
  events: [{
    operation: 'management.assignment', user_id: 'employee_0001', target_user_id: 'employee_0002', source: 'admin',
    summary: '分配 · 资料编辑 v1', kb_id: 'dap_a', space_id: 'dap_default', created_at: '2026-01-01T08:30:00Z', result: 'success',
  }],
};
