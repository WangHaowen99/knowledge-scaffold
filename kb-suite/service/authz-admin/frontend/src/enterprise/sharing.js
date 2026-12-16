import { ACTIONS, SUBJECTS } from './access.js';

export const DEFAULT_POLICY = { space_id: null, enabled: false, subjects: [], actions: [], role_ids: null };

function intersect(parent, chosen) {
  if (parent === null) return chosen;
  if (chosen === null) return parent;
  return chosen.filter((id) => parent.includes(id));
}

export function policyFor(policies, spaceId) {
  const parent = policies.find((p) => p.space_id === null) || DEFAULT_POLICY;
  const local = spaceId && policies.find((p) => p.space_id === spaceId);
  const effective = local ? {
    space_id: spaceId,
    enabled: parent.enabled && local.enabled,
    subjects: intersect(parent.subjects, local.subjects),
    actions: intersect(parent.actions, local.actions),
    role_ids: intersect(parent.role_ids, local.role_ids),
  } : { ...parent, space_id: spaceId };
  return { parent, effective, inherited: !local };
}

export function roleRestriction(policy, role) {
  if (!role.enabled) return '角色已停用';
  if (!policy.enabled) return '共享已关闭';
  if (policy.role_ids !== null && !policy.role_ids.includes(role.role_id)) return '角色未开放';
  const blocked = role.actions.find((key) => !policy.actions.includes(key));
  if (blocked) return '不允许' + ACTIONS[blocked][0];
  return '';
}

export function shareableRoles(roles, policy) {
  if (!policy.subjects.length) return [];
  return roles.filter((r) => r.actions.length && !roleRestriction(policy, r));
}

export function recipients(policy) {
  return policy.subjects.map((key) => SUBJECTS[key]).join('、') || '无';
}

export function policyBody(draft, inherit) {
  const { space_id, enabled, subjects, actions, role_ids } = draft;
  return {
    ...(space_id && { space_id, inherit }),
    enabled, subjects, actions, role_ids,
  };
}
