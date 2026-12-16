import type { KnowledgeAction } from './types';

const actions: Record<KnowledgeAction, string> = {
  read: '阅读与检索', download: '下载原件', upload: '上传资料', update: '更新资料', delete: '删除资料', config: '配置知识库',
};
export const subjects = { user: '组织成员', group: '授权组', all: '组织全员' };
export type SubjectType = keyof typeof subjects;
export interface Subject {
  subject_type: SubjectType;
  subject_id: string;
}
export interface Assignment extends Subject {
  kb_id: string;
  source: 'owner' | 'admin';
  actor_id: string;
  role_id: string;
  role_name: string;
  version: number;
  actions: KnowledgeAction[];
}
export interface ShareRole {
  role_id: string;
  name: string;
  description: string;
  scope: 'platform' | 'tenant';
  version: number;
  enabled: boolean;
  actions: KnowledgeAction[];
}
export interface ShareInfo {
  users: { user_id: string }[];
  groups: { group_id: string; name: string }[];
  roles: ShareRole[];
  policy: {
    enabled: boolean;
    subjects: SubjectType[];
    actions: KnowledgeAction[];
    role_ids: string[] | null;
  };
  assignments: Assignment[];
}

export function actionText(items: KnowledgeAction[]) {
  return items.map((item) => actions[item] ?? item).join('、') || '无';
}

export function ownerShares(info: ShareInfo, kbId: string) {
  return info.assignments.filter((a) => a.kb_id === kbId && a.source === 'owner' && a.actions.length > 0);
}

export function subjectLabel(info: ShareInfo, subject: Subject) {
  if (subject.subject_type === 'all') return subjects.all;
  if (subject.subject_type === 'group') {
    const group = info.groups.find((g) => g.group_id === subject.subject_id);
    if (group) return `${group.name} · ${group.group_id}`;
  }
  return subject.subject_id;
}

export function shareCandidates(info: ShareInfo, kbId: string, owner?: string | null) {
  const taken = new Set(ownerShares(info, kbId).map((a) => `${a.subject_type}:${a.subject_id}`));
  const options: Subject[] = [
    ...info.users.filter((u) => u.user_id !== owner).map((u) => ({ subject_type: 'user' as const, subject_id: u.user_id })),
    ...info.groups.map((g) => ({ subject_type: 'group' as const, subject_id: g.group_id })),
    { subject_type: 'all', subject_id: 'all' },
  ];
  return options.filter((s) => !taken.has(`${s.subject_type}:${s.subject_id}`));
}

export function shareRestriction(policy: ShareInfo['policy'], kind: SubjectType, role?: ShareRole, supported?: KnowledgeAction[]) {
  if (!policy.enabled) return '当前组织或空间已关闭所有者共享';
  if (!policy.subjects.includes(kind)) return `当前策略不允许向${subjects[kind]}共享`;
  if (!role) return '';
  if (!role.enabled) return '角色已停用';
  if (policy.role_ids !== null && !policy.role_ids.includes(role.role_id)) return '此角色不在允许共享的名单中';
  if (!role.actions.length) return '角色没有可用权限';
  const denied = role.actions.filter((a) => !Object.keys(actions).includes(a) || !policy.actions.includes(a));
  if (denied.length) return `超出共享上限的操作为${actionText(denied)}`;
  const missing = supported && role.actions.filter((a) => !supported.includes(a));
  if (missing?.length) return `本库不支持${actionText(missing)}`;
  if (!role.actions.includes('read') && role.actions.some((a) => ['download', 'update', 'delete'].includes(a))) {
    return '下载、更新和删除资料需要阅读与检索权限';
  }
  return '';
}
