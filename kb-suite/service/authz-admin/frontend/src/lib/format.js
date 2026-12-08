export const MEMBER_ROLE_LABELS = {
  owner: '所有者',
  admin: '管理员',
  contributor: '编辑',
  viewer: '访客',
};

export const EDITABLE_MEMBER_ROLES = [
  { value: 'admin', label: '管理员' },
  { value: 'contributor', label: '编辑' },
  { value: 'viewer', label: '访客' },
];

export const SHARE_PERMISSION_LABELS = {
  viewer: '只读',
  editor: '编辑',
  admin: '管理员',
};

export const SHARE_PERMISSION_OPTIONS = [
  { value: 'viewer', label: '只读' },
  { value: 'editor', label: '编辑' },
  { value: 'admin', label: '管理员' },
];

export const PERMISSION_LABELS = {
  'kb.meta': '元信息',
  'kb.view': '查看',
  'kb.retrieve': '检索',
  'kb.export': '下载',
  'kb.write': '写',
  'kb.configure': '改配置',
  'kb.delete': '删除',
  'kb.grant': '共享',
  'space.meta': '空间元信息',
  'space.view': '空间查看',
  'space.configure': '空间配置',
  'space.grant': '空间授权',
  'agent.invoke': '调用智能体',
  'agent.manage': '管理智能体',
};

export const PERMISSION_ORDER = [
  'kb.meta',
  'kb.view',
  'kb.retrieve',
  'kb.export',
  'kb.write',
  'kb.configure',
  'kb.delete',
  'kb.grant',
];

export const ROLE_CATEGORY_LABELS = {
  wk_admin: { label: '管理员', category: '工作空间角色' },
  wk_editor: { label: '编辑', category: '工作空间角色' },
  wk_visitor: { label: '访客', category: '工作空间角色' },
  wk_creator: { label: '创建者', category: '库创建者' },
  wk_share_viewer: { label: '只读', category: '库共享' },
  wk_share_editor: { label: '编辑', category: '库共享' },
  wk_share_admin: { label: '管理员', category: '库共享' },
  owner: { label: '所有者', category: '内置角色' },
  manager: { label: '管理员', category: '内置角色' },
  editor: { label: '编辑', category: '内置角色' },
  reader: { label: '读者', category: '内置角色' },
  asker: { label: '问答者', category: '内置角色' },
};

export const MODE_LABELS = {
  enforce: 'enforce（拦截）',
  shadow: 'shadow（只记录）',
  off: '已关闭',
};

export const OPERATION_LABELS = {
  'weknora.member.add': '添加工作空间成员',
  'weknora.member.role': '修改工作空间成员角色',
  'weknora.member.remove': '移出工作空间成员',
  'weknora.kb_share.add': '添加知识库共享',
  'weknora.kb_share.update': '修改知识库共享权限',
  'weknora.kb_share.remove': '取消知识库共享',
  'authz.link.add': '手动关联账号',
  'authz.link.remove': '解除账号关联',
  'sync.run': '立即同步权限',
  'identity.platform_users': '同步平台用户',
  'identity.snapshot': '同步身份快照',
  'resources.snapshot': '同步资源快照',
  'grants.snapshot': '同步授权快照',
  'grant.create': '新增授权',
  'grant.delete': '删除授权',
  'link.create': '新增账号关联',
  'link.delete': '删除账号关联',
};

export function labelMemberRole(role) {
  if (!role) return '-';
  return MEMBER_ROLE_LABELS[role] || role;
}

export function labelSharePermission(perm) {
  if (!perm) return '-';
  return SHARE_PERMISSION_LABELS[perm] || perm;
}

export function labelPermission(perm) {
  if (!perm) return '-';
  return PERMISSION_LABELS[perm] || perm;
}

export function labelMode(mode) {
  if (!mode) return '-';
  return MODE_LABELS[mode] || mode;
}

export function labelOperation(op) {
  if (!op) return '-';
  return OPERATION_LABELS[op] || op;
}

const AGENT_SHARE_GROUP_RE = /^ext:wk\/o([^/]+)\/viewer$/;
const KB_SHARE_GROUP_RE = /^ext:wk\/o([^/]+)\/s[^/]+\/(?:viewer|editor|admin)$/;
const WORKSPACE_ROLE_KEYS = new Set(['owner', 'wk_admin', 'wk_editor', 'wk_visitor']);

export function classifyGrant(grant) {
  if (!grant || typeof grant !== 'object') return null;
  const role = grant.role;
  const subjectId = typeof grant.subject_id === 'string' ? grant.subject_id : '';
  if (role === 'wk_creator') {
    return { kind: 'kb_creator', spaceId: null };
  }
  if (role === 'wk_share_viewer' && AGENT_SHARE_GROUP_RE.test(subjectId)) {
    return { kind: 'agent_share', spaceId: subjectId.match(AGENT_SHARE_GROUP_RE)[1] };
  }
  if (typeof role === 'string' && role.startsWith('wk_share_')) {
    const match = subjectId.match(KB_SHARE_GROUP_RE);
    return { kind: 'kb_share', spaceId: match ? match[1] : null };
  }
  if ((grant.resource_type === 'space' || grant.via === 'space_inherited') && WORKSPACE_ROLE_KEYS.has(role)) {
    return { kind: 'workspace_role', spaceId: null };
  }
  return null;
}

export function labelGrantRole(role, fallbackRoleName, grant = null) {
  const kind = classifyGrant(grant);
  if (kind?.kind === 'agent_share') {
    return '只读（共享智能体）';
  }
  if (kind?.kind === 'workspace_role' && role === 'owner') {
    return '所有者（工作空间角色）';
  }
  const info = ROLE_CATEGORY_LABELS[role];
  if (info) {
    return `${info.label}（${info.category}）`;
  }
  const base = fallbackRoleName || role || '未知角色';
  return base;
}

export function labelMemberStatus(member) {
  if (!member) return { text: '未知', color: 'default' };
  const active = member.active !== false;
  const status = typeof member.status === 'string' ? member.status.toLowerCase() : '';
  if (!active || status === 'disabled' || status === 'inactive') {
    return { text: '停用', color: 'default' };
  }
  if (status === 'pending' || status === 'invited') {
    return { text: '待确认', color: 'warning' };
  }
  return { text: '启用', color: 'success' };
}

export function sortPermissions(perms = []) {
  const uniq = Array.from(new Set((perms || []).filter(Boolean)));
  return uniq.sort((a, b) => {
    const ia = PERMISSION_ORDER.indexOf(a);
    const ib = PERMISSION_ORDER.indexOf(b);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return a.localeCompare(b);
  });
}

export function formatTime(raw) {
  if (!raw || typeof raw !== 'string') return '-';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatShortTime(raw) {
  if (!raw || typeof raw !== 'string') return '';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function isSyncOk(sync) {
  if (!sync || typeof sync !== 'object') return null;
  if (sync.error) return false;
  if (sync.ok === false) return false;
  if (sync.finished_at || sync.started_at || typeof sync.duration_ms === 'number' || sync.ok === true) {
    return true;
  }
  return null;
}

export function formatSyncError(err) {
  if (!err) return '';
  if (typeof err === 'string') return err;
  if (typeof err === 'object') {
    const stage = err.stage ? `[${err.stage}] ` : '';
    return `${stage}${err.reason || err.message || JSON.stringify(err)}`;
  }
  return String(err);
}

export function formatSyncSummary(sync) {
  if (!sync || typeof sync !== 'object') return '无同步摘要';
  const parts = [];
  if (typeof sync.duration_ms === 'number') parts.push(`耗时 ${sync.duration_ms}ms`);
  const deltas = sync.deltas && typeof sync.deltas === 'object' ? sync.deltas : sync;
  if (deltas.resources && typeof deltas.resources === 'object') {
    const r = deltas.resources;
    parts.push(`资源 +${r.added ?? 0} / ~${r.updated ?? 0} / -${r.deleted ?? 0}`);
  }
  if (deltas.identity && typeof deltas.identity === 'object') {
    const id = deltas.identity;
    parts.push(`身份 +${id.added ?? 0} / ~${id.updated ?? 0} / -${id.deleted ?? 0}`);
  }
  if (deltas.grants && typeof deltas.grants === 'object') {
    const g = deltas.grants;
    parts.push(`授权 +${g.added ?? 0} / ~${g.updated ?? 0} / -${g.deleted ?? 0}`);
  }
  const comp = sync.comparison || sync.compare;
  if (comp && typeof comp === 'object') {
    const diff = Array.isArray(comp.differences) ? comp.differences.length : (comp.differences ?? 0);
    const total = comp.total ?? 0;
    const matched = comp.matched ?? 0;
    parts.push(`自检 ${matched}/${total}（差异 ${diff}）`);
  }
  if (sync.skipped) parts.push('内容未变已跳过');
  if (sync.error) parts.push(`失败：${formatSyncError(sync.error)}`);
  return parts.length ? parts.join('，') : '同步完成';
}

export function formatExplainStep(step, names = {}) {
  const users = names.users || {};
  const workspaces = names.workspaces || {};
  const kbs = names.kbs || {};
  if (!step || typeof step !== 'object') return { title: '未知节点', description: '' };

  if (step.kind === 'subject') {
    const label = step.display_name || users[step.id] || step.id;
    return { title: `平台用户：${label}`, description: `${step.type || 'user'}:${step.id || ''}` };
  }
  if (step.kind === 'link') {
    const label = step.display_name || users[step.id] || step.id;
    const methodLabel = step.method === 'manual' ? '手动关联' : '邮箱自动关联';
    return { title: `关联到 WeKnora 用户：${label}`, description: `${methodLabel}（${step.id || ''}）` };
  }
  if (step.kind === 'group') {
    const label = step.display_name || workspaces[step.id] || step.id;
    return { title: `所属组 / 工作空间：${label}`, description: step.id || '' };
  }
  if (step.kind === 'grant') {
    const resName =
      step.resource_type === 'space'
        ? (workspaces[step.resource_id] || step.resource_id)
        : (kbs[step.resource_id] || step.resource_id);
    const viaText = step.via === 'space_inherited' ? '从空间继承' : '直接授在库上';
    const roleLabel = labelGrantRole(step.role, step.role_name, step);
    return {
      title: `授权角色：${roleLabel}（${viaText}）`,
      description: `目标 ${step.resource_type || ''}:${resName || ''}${step.source ? `，来源 ${step.source}` : ''}`,
    };
  }
  if (step.kind === 'target') {
    const label = kbs[step.id] || workspaces[step.id] || step.id;
    return { title: `目标知识库：${label}`, description: `${step.type || 'kb'}:${step.id || ''}` };
  }
  return { title: step.kind, description: step.id || '' };
}

function describeGrantSource(grant, { workspaces = {}, sharedSpaces = {}, kbShares = [] } = {}) {
  const kind = classifyGrant(grant);
  if (kind?.kind === 'agent_share') {
    const spaceName = kind.spaceId ? (sharedSpaces[kind.spaceId] || kind.spaceId) : null;
    return spaceName ? `经共享空间「${spaceName}」的共享智能体` : '经共享智能体';
  }
  if (kind?.kind === 'kb_share') {
    if (kind.spaceId) {
      const spaceName = sharedSpaces[kind.spaceId] || kind.spaceId;
      return `经共享空间「${spaceName}」共享`;
    }
    const matchedSpaces = kbShares
      .map((sh) => sharedSpaces[sh.space_id] || sh.space_id)
      .filter(Boolean);
    const uniqSpaces = Array.from(new Set(matchedSpaces));
    if (uniqSpaces.length === 1) {
      return `经共享空间「${uniqSpaces[0]}」共享`;
    }
    if (uniqSpaces.length > 1) {
      return `经共享空间（${uniqSpaces.join('、')}）共享`;
    }
    return '经共享空间共享';
  }
  if (grant.via === 'space_inherited' || grant.resource_type === 'space') {
    const wsName = workspaces[grant.resource_id] || grant.resource_id;
    return `从工作空间「${wsName}」继承`;
  }
  return '直接授在库上';
}

export function mergeAccessPrincipals(principals = [], links = [], context = {}) {
  const { users = {}, workspaces = {}, sharedSpaces = {}, kbShares = [] } = context;

  const extToPlatform = new Map();
  const platformToExts = new Map();
  for (const link of links || []) {
    if (!link?.platform_user || !link?.external_user) continue;
    extToPlatform.set(link.external_user, link.platform_user);
    if (!platformToExts.has(link.platform_user)) {
      platformToExts.set(link.platform_user, []);
    }
    platformToExts.get(link.platform_user).push(link.external_user);
  }

  const byKey = new Map();

  for (const principal of principals || []) {
    const isPlatform = principal.source === 'platform';
    const isAgent = principal.type === 'agent';
    let key;
    if (isAgent) {
      key = `agent:${principal.id}`;
    } else if (isPlatform) {
      key = `person:${principal.id}`;
    } else {
      const linkedPlatform = extToPlatform.get(principal.id);
      key = linkedPlatform ? `person:${linkedPlatform}` : `ext:${principal.id}`;
    }

    if (!byKey.has(key)) {
      byKey.set(key, {
        key,
        type: principal.type || 'user',
        platformUser: null,
        externalUsers: [],
        grantsMap: new Map(),
      });
    }
    const entry = byKey.get(key);

    if (isPlatform) {
      entry.platformUser = {
        id: principal.id,
        displayName: principal.display_name || principal.id,
      };
    } else if (!isAgent) {
      if (!entry.externalUsers.some((e) => e.id === principal.id)) {
        const mapped = users[principal.id];
        entry.externalUsers.push({
          id: principal.id,
          displayName: principal.display_name || mapped || principal.id,
        });
      }
      const linkedPlatform = extToPlatform.get(principal.id);
      if (linkedPlatform && !entry.platformUser) {
        entry.platformUser = {
          id: linkedPlatform,
          displayName: linkedPlatform,
        };
      }
    } else {
      entry.agentInfo = {
        id: principal.id,
        displayName: principal.display_name || principal.id,
      };
    }

    for (const grant of principal.grants || []) {
      const gid = grant.grant_id || `${grant.role}:${grant.resource_type}:${grant.resource_id}`;
      if (!entry.grantsMap.has(gid)) {
        const classified = classifyGrant(grant);
        entry.grantsMap.set(gid, {
          grantId: gid,
          role: grant.role,
          roleName: grant.role_name,
          roleLabel: labelGrantRole(grant.role, grant.role_name, grant),
          category: classified?.kind || 'other',
          via: grant.via,
          resourceType: grant.resource_type,
          resourceId: grant.resource_id,
          source: grant.source,
          sourceText: describeGrantSource(grant, { workspaces, sharedSpaces, kbShares }),
          permissions: sortPermissions(grant.permissions || []),
          expiresAt: grant.expires_at || null,
        });
      }
    }
  }

  return Array.from(byKey.values()).map((entry) => {
    const grants = Array.from(entry.grantsMap.values());
    const allPerms = sortPermissions(grants.flatMap((g) => g.permissions));
    const roleLabels = Array.from(new Set(grants.map((g) => g.roleLabel)));
    let displayLabel;
    let subtitle = '';
    if (entry.type === 'agent') {
      displayLabel = `${entry.agentInfo?.displayName || entry.key}（智能体）`;
      subtitle = entry.agentInfo?.id || '';
    } else if (entry.externalUsers.length > 0 && entry.platformUser) {
      const extPart = entry.externalUsers.map((e) => e.displayName).join('、');
      displayLabel = `${extPart}（WeKnora）↔ ${entry.platformUser.id}（平台）`;
      subtitle = entry.externalUsers.map((e) => e.id).join(', ');
    } else if (entry.externalUsers.length > 0) {
      const extPart = entry.externalUsers.map((e) => e.displayName).join('、');
      displayLabel = `${extPart}（WeKnora）`;
      subtitle = entry.externalUsers.map((e) => e.id).join(', ');
    } else {
      displayLabel = `${entry.platformUser?.id || entry.key}（平台）`;
      subtitle = entry.platformUser?.id || '';
    }
    return {
      key: entry.key,
      type: entry.type,
      displayLabel,
      subtitle,
      platformUser: entry.platformUser,
      externalUsers: entry.externalUsers,
      roleLabels,
      permissions: allPerms,
      grants,
    };
  });
}

export function buildStateNameMaps(state) {
  const workspaces = {};
  const users = {};
  const kbs = {};
  const spaces = {};
  if (!state || typeof state !== 'object') {
    return { workspaces, users, kbs, spaces };
  }
  for (const ws of state.workspaces || []) {
    if (!ws?.name) continue;
    if (ws.id != null) workspaces[String(ws.id)] = ws.name;
    if (ws.authz_id) workspaces[String(ws.authz_id)] = ws.name;
  }
  for (const u of state.users || []) {
    const name = u?.username || u?.email;
    if (!name) continue;
    if (u.id != null) users[String(u.id)] = name;
    if (u.authz_id) users[String(u.authz_id)] = name;
  }
  for (const kb of state.kbs || []) {
    if (!kb?.name) continue;
    if (kb.id != null) kbs[String(kb.id)] = kb.name;
    if (kb.authz_id) kbs[String(kb.authz_id)] = kb.name;
  }
  for (const sp of state.shared_spaces || []) {
    if (sp?.id != null && sp?.name) {
      spaces[String(sp.id)] = sp.name;
    }
  }
  return { workspaces, users, kbs, spaces };
}

export function formatAuditSummary(item, names = {}) {
  if (!item || typeof item !== 'object') return '-';
  const detail = item.detail;
  const op = item.operation;
  if (!detail || typeof detail !== 'object') {
    return item.object || '-';
  }

  const wsMap = names.workspaces || {};
  const userMap = names.users || {};
  const kbMap = names.kbs || {};
  const spaceMap = names.spaces || {};

  const wsName = detail.workspace_name || (detail.workspace_id != null ? wsMap[String(detail.workspace_id)] : null) || detail.workspace_id || '-';
  const userName = detail.user_name || (detail.user_id != null ? userMap[String(detail.user_id)] : null) || detail.user_id || '-';
  const kbName = detail.kb_name || (detail.kb_id != null ? kbMap[String(detail.kb_id)] : null) || detail.kb_id || '-';
  const spaceId = detail.space_id || detail.after?.space_id || detail.before?.space_id || null;
  const spaceName = detail.space_name || (spaceId != null ? spaceMap[String(spaceId)] : null) || spaceId;

  if (op === 'weknora.member.add') {
    const role = labelMemberRole(detail.after?.role);
    return `向 ${wsName} 添加 ${userName}，角色：${role}`;
  }
  if (op === 'weknora.member.role') {
    const before = labelMemberRole(detail.before?.role);
    const after = labelMemberRole(detail.after?.role);
    return `把 ${wsName} 中 ${userName} 的角色从${before}改为${after}`;
  }
  if (op === 'weknora.member.remove') {
    const before = labelMemberRole(detail.before?.role);
    return `从 ${wsName} 移出 ${userName}（原角色：${before}）`;
  }
  if (op === 'weknora.kb_share.add') {
    const perm = labelSharePermission(detail.after?.permission);
    return `把 ${kbName} 共享到 ${spaceName || '-'}，权限：${perm}`;
  }
  if (op === 'weknora.kb_share.update') {
    const before = labelSharePermission(detail.before?.permission);
    const after = labelSharePermission(detail.after?.permission);
    if (spaceName) {
      return `把 ${kbName} 在 ${spaceName} 的共享权限从${before}改为${after}`;
    }
    return `把 ${kbName} 的共享权限从${before}改为${after}`;
  }
  if (op === 'weknora.kb_share.remove') {
    const before = labelSharePermission(detail.before?.permission);
    if (spaceName) {
      return `取消 ${kbName} 在 ${spaceName} 的共享（原权限：${before}）`;
    }
    return `取消 ${kbName} 的共享（原权限：${before}）`;
  }
  if (op === 'authz.link.add') {
    const extId = detail.after?.external_user;
    const extName = detail.external_user_name || (extId ? userMap[String(extId)] : null) || extId || '-';
    return `关联平台用户 ${detail.after?.platform_user || '-'} 与 ${extName}`;
  }
  if (op === 'authz.link.remove') {
    const b = detail.before;
    if (b?.platform_user || b?.external_user) {
      const extName = detail.external_user_name || (b.external_user ? userMap[String(b.external_user)] : null) || b.external_user || '-';
      return `解除平台用户 ${b.platform_user || '-'} 与 ${extName} 的关联`;
    }
    return `解除关联 ${item.object || '-'}`;
  }
  if (op === 'sync.run') {
    return formatSyncSummary(detail.sync);
  }
  return item.object || JSON.stringify(detail).slice(0, 120);
}

const MEMBER_ROLE_PRIORITY = { owner: 0, admin: 1, contributor: 2, viewer: 3 };

function compareNames(a, b) {
  return String(a || '').localeCompare(String(b || ''), 'zh-CN', { numeric: true, sensitivity: 'base' });
}

export function resolveUserWorkspaceRoles(username, state, links = []) {
  const roles = {};
  if (!username || !state || typeof state !== 'object') return roles;
  const externalIds = new Set();
  for (const link of links || []) {
    if (link?.platform_user === username && link?.external_user) {
      externalIds.add(String(link.external_user));
    }
  }
  if (externalIds.size === 0) return roles;
  const rawIds = new Set();
  for (const eid of externalIds) {
    if (eid.startsWith('ext:wk/')) rawIds.add(eid.slice('ext:wk/'.length));
  }
  for (const ws of state.workspaces || []) {
    if (!ws || ws.id == null) continue;
    const wsId = String(ws.id);
    let bestRole = null;
    let bestRank = 999;
    for (const member of ws.members || []) {
      const authzUid = member?.authz_user_id ? String(member.authz_user_id) : '';
      const rawUid = member?.user_id != null ? String(member.user_id) : '';
      if (!externalIds.has(authzUid) && !rawIds.has(rawUid)) continue;
      const role = member?.role;
      if (!role) continue;
      const rank = MEMBER_ROLE_PRIORITY[role] ?? 100;
      if (rank < bestRank) {
        bestRank = rank;
        bestRole = role;
      }
    }
    if (bestRole) roles[wsId] = bestRole;
  }
  return roles;
}

export function groupMatrixByWorkspace(rows = [], options = {}) {
  const { workspaces = [], workspaceRoles = {} } = options;
  const wsNameById = {};
  for (const ws of workspaces || []) {
    if (ws && ws.id != null) {
      wsNameById[String(ws.id)] = ws.name || `工作空间 ${ws.id}`;
    }
  }

  const byWs = new Map();
  for (const row of rows || []) {
    const wsId = row?.workspace_id != null ? String(row.workspace_id) : '';
    if (!byWs.has(wsId)) {
      byWs.set(wsId, {
        workspaceId: wsId,
        workspaceName: wsNameById[wsId] || row?.workspace_name || wsId || '未分组',
        rows: [],
      });
    }
    byWs.get(wsId).rows.push(row);
  }

  const groups = Array.from(byWs.values()).map((group) => {
    const sortedRows = [...group.rows].sort((a, b) => compareNames(a?.kb_name || a?.kb_id, b?.kb_name || b?.kb_id));
    const role = workspaceRoles?.[group.workspaceId] || null;
    const hasAllowed = sortedRows.some((r) => Object.values(r?.decisions || {}).some(Boolean));
    let roleStatus;
    if (role) {
      roleStatus = labelMemberRole(role);
    } else if (hasAllowed) {
      roleStatus = '不是成员，经共享空间访问';
    } else {
      roleStatus = '不是成员';
    }
    return {
      workspaceId: group.workspaceId,
      workspaceName: group.workspaceName,
      isMember: Boolean(role),
      role,
      roleStatus,
      hasAllowed,
      rows: sortedRows,
    };
  });

  groups.sort((a, b) => {
    if (a.isMember !== b.isMember) return a.isMember ? -1 : 1;
    return compareNames(a.workspaceName, b.workspaceName);
  });

  return groups;
}

export function groupKbsByWorkspace(kbs = [], workspaces = []) {
  const wsNameById = {};
  for (const ws of workspaces || []) {
    if (ws && ws.id != null) {
      wsNameById[String(ws.id)] = ws.name || `工作空间 ${ws.id}`;
    }
  }

  const byWs = new Map();
  for (const kb of kbs || []) {
    const wsId = kb?.workspace_id != null ? String(kb.workspace_id) : '';
    if (!byWs.has(wsId)) {
      byWs.set(wsId, {
        workspaceId: wsId,
        workspaceName: wsNameById[wsId] || wsId || '未分组',
        kbs: [],
      });
    }
    byWs.get(wsId).kbs.push(kb);
  }

  const groups = Array.from(byWs.values()).map((group) => ({
    workspaceId: group.workspaceId,
    workspaceName: group.workspaceName,
    kbs: [...group.kbs].sort((a, b) => compareNames(a?.name || a?.id, b?.name || b?.id)),
  }));

  groups.sort((a, b) => compareNames(a.workspaceName, b.workspaceName));
  return groups;
}

export function findCoveringAgentShares(kb, agentShares = []) {
  if (!kb) return [];
  const kbId = String(kb.id || '');
  const wsId = String(kb.workspace_id || '');
  return (agentShares || []).filter((share) => {
    if (!share || String(share.source_workspace_id || '') !== wsId) return false;
    if (share.kb_selection_mode === 'all') return true;
    if (share.kb_selection_mode === 'selected') {
      return Array.isArray(share.knowledge_bases) && share.knowledge_bases.map(String).includes(kbId);
    }
    return false;
  });
}

export function countAccessByCategory(mergedPrincipals = []) {
  const sets = {
    workspace_role: new Set(),
    kb_creator: new Set(),
    kb_share: new Set(),
    agent_share: new Set(),
  };
  for (const principal of mergedPrincipals || []) {
    const key = principal?.key;
    if (!key) continue;
    for (const grant of principal.grants || []) {
      const cat = grant?.category;
      if (cat && sets[cat]) {
        sets[cat].add(key);
      }
    }
  }
  return {
    workspace_role: sets.workspace_role.size,
    kb_creator: sets.kb_creator.size,
    kb_share: sets.kb_share.size,
    agent_share: sets.agent_share.size,
  };
}
