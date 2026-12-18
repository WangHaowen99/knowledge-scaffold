import { BACKEND, canManageOrganization, groupMembers, isManagedBackend, matches } from './management.js';

// The server returns one organization, restricted to this administrator's spaces.
// Recheck selections against each fresh response, including removed spaces and libraries.
export function libraryScope(data, selection = {}) {
  const byId = new Map(data.spaces.map((s) => [s.space_id, s]));
  const visible = data.kbs.filter((k) => byId.get(k.space_id)?.backend_id === k.backend_id);
  let ids = (selection.spaces || []).filter((id) => byId.has(id));
  if (!canManageOrganization(data.scope) && !ids.length && data.spaces.length) {
    ids = [visible[0]?.space_id ?? data.spaces[0].space_id];
  }
  const filter = new Set(ids);
  const libraries = filter.size ? visible.filter((k) => filter.has(k.space_id)) : visible;
  const library = libraries.find((k) => k.kb_id === selection.kb)
    ?? (ids.length === 1 && libraries[0]?.backend_id === 'ojw' ? libraries[0] : undefined);
  return {
    spaceIds: ids, libraries, library,
    space: byId.get(library?.space_id ?? (ids.length === 1 ? ids[0] : null)),
  };
}

// Keep organization-wide grants once per library. Expand only verified members
// and retain the actions of each grant snapshot, even if its role has changed.
export function accessIndex(data, libraries) {
  if (data.directory_warning) return [];
  const users = new Set(data.users.map((u) => u.user_id));
  const groups = new Map(data.groups.map((g) => [g.group_id, g]));
  const members = new Map();
  const index = new Map();
  const add = (entry, user, grant) => {
    if (!users.has(user)) return;
    if (!entry.personal.has(user)) entry.personal.set(user, []);
    entry.personal.get(user).push(grant);
  };
  for (const library of libraries) {
    if (!isManagedBackend(library.backend_id)) continue;
    const entry = { library, personal: new Map(), everyone: [] };
    add(entry, library.owner, { source: 'ownership' });
    index.set(library.kb_id, entry);
  }
  for (const grant of data.assignments) {
    const entry = index.get(grant.kb_id);
    if (!entry || !grant.actions.length) continue;
    const { subject_type: type, subject_id: id } = grant;
    if (type === 'all') entry.everyone.push(grant);
    if (type === 'user') add(entry, id, grant);
    if (type === 'group') {
      if (!members.has(id)) members.set(id, groupMembers(groups, id));
      for (const user of members.get(id)) add(entry, user, grant);
    }
  }
  return Array.from(index.values(), (entry) => ({
    ...entry, users: entry.everyone.length ? users : null,
  }));
}

export function accessPage(index, names, search, page, size) {
  const rows = [];
  let total = 0;
  const start = (page - 1) * size;
  for (const { library, personal, everyone, users } of index) {
    const whole = matches(search, names.kb(library.kb_id), names.space(library.space_id), BACKEND[library.backend_id]);
    const count = users ? users.size : personal.size;
    if (whole && (total + count <= start || rows.length === size)) {
      total += count;
      continue;
    }
    for (const user of users || personal.keys()) {
      if (!whole && !matches(search, user, names.user(user))) continue;
      if (++total <= start || rows.length === size) continue;
      const grants = [...(personal.get(user) || []), ...everyone];
      const actions = [...new Set(grants.flatMap((g) => g.actions || []))];
      rows.push({ user, library, grants, actions });
    }
  }
  return { rows, total };
}
