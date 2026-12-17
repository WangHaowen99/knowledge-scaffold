// Synthetic Hub responses for the plugin workbench's development mock.
import { newRequestId } from '../requestIds.js';

export function registerHubMetadata({ on, json, err }, releasesFor, page, zip) {
  const credentials = new Map();
  const MAX_CREDENTIALS = 3;
  function active(user) {
    const now = Date.now() / 1000;
    const list = (credentials.get(user.username) || []).filter(
      (entry) => entry.expires_at === null || entry.expires_at > now,
    );
    credentials.set(user.username, list);
    return list;
  }
  on('GET', '/hub/query-credentials', ({ user }) => json(200, { items: active(user) }));
  on('POST', '/hub/query-credentials', ({ body, user }) => {
    const list = active(user);
    if (list.length >= MAX_CREDENTIALS) {
      return err(409, 'query_credential_exists', `当前账号有效查询凭证已达上限（最多 ${MAX_CREDENTIALS} 个）`);
    }
    const days = body.ttl_days === undefined ? 1 : body.ttl_days;
    if (![1, 7, 30, null].includes(days)) return err(400, 'invalid_argument', '有效期无效');
    const id = newRequestId();
    const created = Math.floor(Date.now() / 1000);
    const entry = { id, created_at: created, expires_at: days === null ? null : created + days * 86400 };
    credentials.set(user.username, [entry, ...list]);
    return json(201, { ...entry, token: `hubq_${id}.${(newRequestId() + newRequestId()).slice(0, 43)}` });
  });
  on('DELETE', '/hub/query-credentials/([^/]+)', ({ m, user }) => {
    const list = active(user);
    const next = list.filter((entry) => entry.id !== m[1]);
    if (next.length !== list.length) {
      credentials.set(user.username, next);
      return json(200, { id: m[1], revoked: true });
    }
    const ownedByOther = [...credentials.values()].some((arr) => arr.some((entry) => entry.id === m[1]));
    return ownedByOther ? missing() : json(200, { id: m[1], revoked: true });
  });

  const missing = () => err(404, 'not_found', '知识包、版本或文件不存在');
  const summaryOverrides = new Map();
  const changes = (packageId) => releasesFor(packageId)?.map((row, i, releases) => {
    const override = summaryOverrides.get(`${packageId}:${row.release_id}`);
    return {
      ...row, published_at: row.created_at, publisher: { sub: 'operator_a' }, change_type: 'modeling_content',
      previous: releases[i + 1] || null, previous_release_id: releases[i + 1]?.release_id ?? null,
      previous_version: releases[i + 1]?.version ?? null,
      summary_text: override?.summary_text ?? row.summary_text ?? '合成示例版本',
      summary_source: override?.summary_source ?? row.summary_source ?? 'rule',
      summary_status: override?.summary_status ?? row.summary_status ?? 'ready',
      summary_points: [],
      iteration_commits: [
        {
          commit: 'a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2',
          version_label: `v0.${Math.max(1, releases.length - i + 1)}`,
          message: 'assistant: 补充业务对象与校验规则',
          author: 'operator_a',
          source: 'assistant',
          committed_at: row.created_at,
        },
      ],
      summary: { files: { added: 0, modified: 0, deleted: 0, unchanged: 0 }, categories: {}, affected_categories: [] },
    };
  });
  const root = '/hub/package-metadata/([^/]+)';
  on('GET', root + '/changes', ({ m, query }) => {
    const items = changes(m[1]);
    return items ? json(200, page(items, query)) : missing();
  });
  on('GET', root + '/changes/([^/]+)', ({ m }) => {
    const entry = changes(m[1])?.find((row) => row.release_id === m[2]);
    return entry ? json(200, entry) : missing();
  });
  on('POST', root + '/changes/([^/]+)/summary/retry', ({ m }) => {
    const entry = changes(m[1])?.find((row) => row.release_id === m[2]);
    if (!entry) return missing();
    summaryOverrides.set(`${m[1]}:${m[2]}`, { summary_status: 'pending', summary_source: 'ai', summary_text: '' });
    return json(200, { ontology_id: m[1], release_id: m[2], summary_status: 'pending', summary_source: 'ai' });
  });
  on('GET', root + '/(?:changes|releases)/([^/]+)/files', ({ m, query }) =>
    releasesFor(m[1])?.some((row) => row.release_id === m[2]) ? json(200, page([], query)) : missing());
  on('GET', root + '/(?:changes|releases)/([^/]+)/file', missing);
  on('GET', '/hub/packages/([^/]+)/releases/([^/]+)/download', ({ m }) =>
    releasesFor(m[1])?.some((row) => row.release_id === m[2])
      ? new Response(zip(), { headers: { 'Content-Type': 'application/zip' } }) : missing());
}
