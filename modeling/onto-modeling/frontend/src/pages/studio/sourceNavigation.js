import { parseHash } from '../../app/router.js';
import { reportIdOf } from '../reports/reportModel.js';

export async function findUpstreamSource(api, pid, entry, item) {
  if (!entry || !(item.type === 'source' || (item.type === 'heading' && /^(research|reports)\//.test(item.path)))) return null;
  const result = await api.upstreamMaterials(pid, entry);
  return (result.items || []).find((candidate) => candidate.path === item.path) || null;
}

// Old report links carry the originating Studio route. Resolve that entry through
// the ordinary API; the server still verifies the citation and fixed release.
export async function inheritedReportSource(api, pid, query) {
  if (!query?.report || !query.section || !query.from) return null;
  let origin;
  try { origin = parseHash(query.from); } catch { return null; }
  if (origin.name !== 'project' || origin.projectId !== pid || !['studio', 'studio-table'].includes(origin.page)
      || !origin.query.entry) return null;
  const entry = await api.studioEntry(pid, origin.query.entry);
  const result = await api.upstreamMaterials(pid, entry.path);
  const item = (result.items || []).find((candidate) => /^(research|reports)\//.test(candidate.path)
    && reportIdOf(candidate.path) === query.report);
  return item ? { entry: entry.path, item } : null;
}
