import { canManageOrganization, groupMembers, isManagedBackend } from './management.js';

export const ACTIONS = {
  read: ['阅读与检索', '查看内容、搜索和引用'],
  download: ['下载原件', '保存知识库中的原始文件'],
  upload: ['上传资料', '只新增，不覆盖已有内容'],
  update: ['更新资料', '重新解析单篇资料，不支持替换原件'],
  delete: ['删除资料', '移除库内资料，不含删库'],
  config: ['配置知识库', '仅可修改库名和说明'],
};
export const SUBJECTS = { user: '组织成员', group: '授权组', all: '组织全员' };
export const SOURCES = { admin: '管理员分配', owner: '所有者共享', ownership: '创建知识库' };
export const ROLE_SCOPE = { tenant: '组织自定义', platform: '平台模板' };
const requiresRead = ['download', 'update', 'delete'];

export function actionLabels(actions) {
  return Object.keys(ACTIONS).filter((key) => actions.includes(key)).map((key) => ACTIONS[key][0]).join('、') || '无';
}

export function toggleItem(items, key, checked) {
  return checked ? [...items, key] : items.filter((item) => item !== key);
}

export function toggleAction(actions, key, checked) {
  const next = new Set(toggleItem(actions, key, checked));
  if (checked && requiresRead.includes(key)) next.add('read');
  if (!next.has('read')) requiresRead.forEach((action) => next.delete(action));
  return Object.keys(ACTIONS).filter((action) => next.has(action));
}

export function canEditRole(scope, roleScope) {
  return roleScope === 'tenant' ? canManageOrganization(scope) : scope === 'platform' && roleScope === 'platform';
}

export function roleBody(draft, original, copy = false) {
  const { scope, name, description, enabled, actions } = draft;
  const body = { scope, name: name.trim(), description: description.trim(), enabled, actions };
  if (!original) return body;
  if (copy) return { ...body, copied_from: original.role_id };
  return { ...body, scope: original.scope, role_id: original.role_id, version: original.version };
}

export function libraryAssignments(data, library) {
  if (!isManagedBackend(library.backend_id)) return [];
  return data.assignments.filter((a) => a.kb_id === library.kb_id && a.actions.length);
}

export function assignmentTargets(data, library, assignments, names) {
  if (data.directory_warning || !isManagedBackend(library.backend_id)) return [];
  const assigned = new Set(assignments.filter((a) => a.source === 'admin')
    .map((a) => a.subject_type + ':' + a.subject_id));
  const targets = [];
  const add = (subject_type, subject_id) => {
    const value = subject_type + ':' + subject_id;
    if (assigned.has(value)) return;
    const target = { subject_type, subject_id };
    const name = names.subject(target);
    targets.push({ value, label: subject_type === 'group' ? name + ' · 授权组' : name, ...target });
  };
  for (const user of data.users) if (user.user_id !== library.owner) add('user', user.user_id);
  for (const group of data.groups) add('group', group.group_id);
  add('all', 'all');
  return targets;
}

export function assignmentBody(kb_id, target, role, remove = false) {
  if (target.source && target.source !== 'admin') throw new Error('仅可修改管理员分配的权限。');
  const { subject_type, subject_id } = target;
  const { role_id, version } = remove ? target : role;
  return { kb_id, subject_type, subject_id, role_id, version, remove };
}

export function revokeShareBody(kb_id, row) {
  if (row.source !== 'owner' || row.kb_id !== kb_id) throw new Error('请选择当前知识库的所有者共享。');
  const { subject_type, subject_id, role_id, version, actor_id: shared_by, actions } = row;
  return { kb_id, subject_type, subject_id, role_id, version, shared_by, actions };
}

// Use only remaining snapshots to describe the effect of replacing one grant.
// The personal lookup always uses the service's answer, including its paths.
export function otherActions(assignments, groups, target, excluded) {
  if (!target) return [];
  const tree = new Map(groups.map((g) => [g.group_id, g]));
  const actions = new Set();
  for (const row of assignments) {
    if (row === excluded) continue;
    const same = target.subject_type === row.subject_type && target.subject_id === row.subject_id;
    const throughGroup = target.subject_type === 'user' && row.subject_type === 'group'
      && groupMembers(tree, row.subject_id).has(target.subject_id);
    if (same || row.subject_type === 'all' || throughGroup) row.actions.forEach((a) => actions.add(a));
  }
  return [...actions];
}
