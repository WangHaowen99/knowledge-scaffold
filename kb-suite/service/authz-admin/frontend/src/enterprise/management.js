import { ApiError, apiFetch } from '../lib/api.js';

export const ACCESS_KEY = 'openjiuwen_access_token';
export const ROLE = { platform: '平台知识管理员', tenant: '组织知识管理员', space: '空间管理员' };
export const BACKEND = { dap: 'DA', weknora: 'WeKnora', ojw: 'OJW-Knora' };
export const MANAGED_BACKENDS = new Set(['dap', 'weknora']);
export const isManagedBackend = (id) => MANAGED_BACKENDS.has(id);

export function creationBackends(enabled) {
  return enabled?.length ? enabled.filter(isManagedBackend) : ['dap'];
}

export function spaceLabel(space, names, showBackend = true) {
  const name = names.space(space.space_id);
  return showBackend ? name + ' · ' + BACKEND[space.backend_id ?? 'dap'] : name;
}

export const ACCESS = { viewer: '阅读与检索', reader: '阅读、检索与下载' };
export const ID_PATTERN = /^[A-Za-z0-9_./:@%~+-]{1,220}$/;

export async function requestManagement(action, body, signal) {
  const bearer = window.localStorage.getItem(ACCESS_KEY);
  if (!bearer) throw new ApiError(401, '请返回管理后台登录后进入。');
  const data = await apiFetch(`/api/enterprise/${action}`, {
    method: 'POST', body, bearer, signal,
  });
  if (action === 'overview') {
    if (!Array.isArray(data?.tenants) || data.tenant_id !== (body.tenant_id ?? null)) {
      throw new ApiError(502, '暂时无法获取管理范围。');
    }
    return {
      users: [], spaces: [], kbs: [], groups: [], documents: [], events: [], scopes: [],
      assignments: [], roles: [], policies: [], ...data,
    };
  }
  if (action === 'lookup' && (!Array.isArray(data?.actions) || !Array.isArray(data.sources)
    || !Array.isArray(data.creatable_spaces) || typeof data.owner !== 'boolean')) {
    throw new ApiError(502, '暂时无法获取个人权限，请重新查询。');
  }
  if (action === 'policy-preview' && (!data?.revision || !Array.isArray(data.impacts))) {
    throw new ApiError(502, '未获取到有效的影响预览，请重试。');
  }
  if (['weknora-settings/get', 'weknora-settings/put'].includes(action)
    && (!data?.chat || !data.embedding || !Array.isArray(data.providers))) {
    throw new ApiError(502, '未获取到完整的模型配置，请刷新后重试。');
  }
  if (action === 'weknora-settings/test' && (typeof data?.ok !== 'boolean' || data.kind !== body.kind)) {
    throw new ApiError(502, '未获取到有效的模型测试结果，请重试。');
  }
  return data;
}

export function errorText(error) {
  if (error.status === 401) return '登录已失效，请返回管理后台重新登录。';
  if (error.status === 422 && error.message.includes('[object Object]')) {
    return '提交的信息不完整或格式有误，请检查后重试。';
  }
  return error instanceof ApiError ? error.message : '连接失败，请刷新后核对结果。';
}

export function scopeRoles(scope, spaces) {
  const roles = [];
  if (scope === 'platform') roles.push('tenant');
  if (['platform', 'tenant'].includes(scope) && spaces.some((s) => isManagedBackend(s.backend_id))) {
    roles.push('space');
  }
  return roles;
}

export function candidates(users, excluded = []) {
  const unavailable = new Set(excluded);
  return users.filter((user) => !unavailable.has(user.user_id))
    .map(({ user_id, name }) => ({ value: user_id, label: name || user_id }));
}

export function matches(search, ...values) {
  const term = search.trim().toLowerCase();
  return !term || values.some((v) => String(v ?? '').toLowerCase().includes(term));
}

export function canManageOrganization(scope) {
  return scope === 'platform' || scope === 'tenant';
}

export function resourceLabel(name, id) {
  return name && name !== id ? `${name} · ${id}` : id;
}

export function groupOptions(groups, excluded = [], format = resourceLabel) {
  const unavailable = new Set(excluded);
  return groups.filter((g) => !unavailable.has(g.group_id))
    .map((g) => ({ value: g.group_id, label: format(g.name, g.group_id) }));
}

// The existing space and group APIs upsert by ID. Keep names editable and generate
// a separate key even on HTTP deployments where randomUUID is unavailable.
export function newResourceId(prefix) {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return prefix + '_' + Array.from(bytes, (v) => v.toString(16).padStart(2, '0')).join('');
}

export function resourceNames(data) {
  const defaults = new Map([
    ['ojw_default', '只读空间'], ['dap_default', '默认空间'], ['wk_default', 'WeKnora 默认空间'],
  ]);
  const labels = (items, key, fallback) => {
    const counts = new Map();
    return new Map(items.map((item) => {
      const name = item.name && item.name !== item[key] ? item.name
        : key === 'space_id' ? defaults.get(item.space_id) || fallback : fallback;
      const count = (counts.get(name) || 0) + 1;
      counts.set(name, count);
      return [item[key], count > 1 ? name + '（' + count + '）' : name];
    }));
  };
  const groups = labels(data.groups, 'group_id', '未命名授权组');
  const users = new Map(candidates(data.users).map(({ value, label }) => [value, label]));
  const spaces = labels(data.spaces, 'space_id', '未命名空间');
  const kbs = labels(data.kbs, 'kb_id', '未命名知识库');
  const user = (id) => users.get(id) || id;
  const group = (id) => groups.get(id) || '已移除的授权组';
  return {
    tenant: data.tenants.find((t) => t.tenant_id === data.tenant_id)?.name || data.tenant_id,
    user, group,
    space: (id) => spaces.get(id) || '原知识空间',
    kb: (id) => kbs.get(id) || '原知识库',
    subject: ({ subject_type: type, subject_id: id }) =>
      type === 'all' ? '组织全员' : type === 'group' ? group(id) : user(id),
  };
}

function* groupMemberships(groupsById, id) {
  const pending = new Set([id]);
  for (const key of pending) {
    const group = groupsById.get(key);
    if (!group) continue;
    for (const user of group.user_ids) yield [user, key];
    for (const child of group.group_ids) pending.add(child);
  }
}

export function groupMembers(groupsById, id) {
  const members = new Set();
  for (const [user] of groupMemberships(groupsById, id)) members.add(user);
  return members;
}

// Keep every direct membership but show each verified person only once.
export function groupRoster(groupsById, id, visibleUsers) {
  const sources = new Map();
  for (const [user, group] of groupMemberships(groupsById, id)) {
    if (!visibleUsers.has(user)) continue;
    if (!sources.has(user)) sources.set(user, new Set());
    sources.get(user).add(group);
  }
  return Array.from(sources, ([user, groups]) => ({ user, groups: [...groups] }));
}

// Selecting an ancestor as a child would create a cycle.
export function excludedSubgroups(groups, id) {
  if (!id) return [];
  const parents = new Map();
  for (const group of groups) {
    for (const child of group.group_ids) {
      if (!parents.has(child)) parents.set(child, []);
      parents.get(child).push(group.group_id);
    }
  }
  const seen = new Set([id]);
  for (const child of seen) {
    for (const parent of parents.get(child) || []) seen.add(parent);
  }
  return [...seen];
}

export function spacePolicy({ space_id, name, create_all, create_users, create_groups }) {
  return {
    space_id, name: name.trim(), create_all,
    create_users: create_all ? [] : create_users,
    create_groups: create_all ? [] : create_groups,
  };
}

export function grantBody(kb_id, doc_id, { user_id, group_id, role }, remove) {
  return { kb_id, ...(doc_id && { doc_id }), ...(user_id ? { user_id } : { group_id }), role, remove };
}

export function grantsFor(grants, kbId, docId = null) {
  return grants.filter((g) => g.kb_id === kbId && (g.doc_id ?? null) === docId);
}
