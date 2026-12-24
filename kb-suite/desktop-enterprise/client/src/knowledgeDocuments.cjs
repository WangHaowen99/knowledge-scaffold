'use strict';

const MAX_HITS = 8;
const PAGE_SIZE = 20;

function withinFolder(path, parent) {
  if (!parent) return true;
  return typeof path === 'string' && !path.includes('\\') && !path.split('/').some(p => !p || p === '.' || p === '..') &&
    (path === parent || path.startsWith(parent + '/'));
}

// Keep disjoint folders, count a parent and its descendants only once.
function distinctScopes(refs) {
  const unique = new Map();
  for (const ref of refs) unique.set(JSON.stringify([ref.kb_id, ref.folder?.path]), ref);
  const scopes = [...unique.values()];
  return scopes.filter(ref => !scopes.some(other => other !== ref && other.kb_id === ref.kb_id &&
    withinFolder(ref.folder?.path, other.folder?.path)));
}

function inScope(ref, item) {
  return item?.kb_id === ref.kb_id && withinFolder(item.folder_path, ref.folder?.path);
}

function pageInfo(page, offset, returned) {
  const total = Number.isSafeInteger(page.total) && page.total >= 0 ? page.total : null;
  const end = offset + returned;
  if (returned && total !== null && end > total) throw new Error('Invalid document count');
  const more = returned > 0 && (total === null || end < total || returned < page.items.length);
  return { total, offset, next_offset: more ? end : null };
}

function checkDocumentId(value) {
  if (typeof value !== 'string' || !value || value.length > 512 || /[/?#%\\\s]/.test(value) || value.includes('..')) {
    throw new Error('Invalid document reference');
  }
}

async function listDocuments(rpc, ref, { offset = 0, limit = PAGE_SIZE, query = '' } = {}) {
  const params = { kb_id: ref.kb_id, offset, limit, include_summary: false };
  if (ref.folder) Object.assign(params, { folder: ref.folder.path, recursive: true });
  if (query.trim()) params.q = query.trim();
  const page = await rpc('docs.list', params);
  if (!Array.isArray(page?.items)) throw new Error('Invalid document list');
  const items = [];
  for (const doc of page.items.slice(0, limit)) {
    if (!inScope(ref, doc)) throw new Error('Unexpected document outside selected scope');
    checkDocumentId(doc.id);
    items.push({ doc_id: doc.id, name: String(doc.file_name || doc.title || '').slice(0, 300),
      folder: doc.folder_path || '', status: doc.parse_status });
  }
  return { ...pageInfo(page, offset, items.length), items };
}

async function readDocument(rpc, ref, { doc_id, offset = 0, limit = 5 }) {
  checkDocumentId(doc_id);
  // A model-supplied ID is not evidence that the document belongs to this selection.
  const doc = await rpc('docs.get', { doc_id });
  if (doc?.id !== doc_id || !inScope(ref, doc)) throw new Error('Document outside selection');
  const page = await rpc('docs.chunks', { doc_id, offset, limit });
  if (!Array.isArray(page?.items)) throw new Error('Invalid document chunks');
  const items = page.items.slice(0, limit).map(chunk => {
    if (typeof chunk?.content !== 'string' || (chunk.doc_id != null && chunk.doc_id !== doc_id)) {
      throw new Error('Invalid document content');
    }
    return { seq: chunk.seq, section: String(chunk.context_header || '').slice(0, 300), content: chunk.content };
  });
  return { doc_id, name: String(doc.file_name || doc.title || '').slice(0, 300),
    status: doc.parse_status, ...pageInfo(page, offset, items.length), items };
}

async function searchKnowledge(rpc, refs, query) {
  const kb_ids = [...new Set(refs.map(ref => ref.kb_id))];
  // The search API filters by KB, so over-fetch before narrowing to the selected folders.
  const result = await rpc('search', { query, kb_ids, top_k: refs.some(ref => ref.folder) ? 32 : MAX_HITS });
  if (!Array.isArray(result?.items)) throw new Error('Invalid knowledge result');
  const items = [];
  for (const hit of result.items) {
    if (typeof hit?.content !== 'string' || !hit.content.trim()) continue;
    const ref = refs.find(candidate => inScope(candidate, hit));
    if (!ref) continue;
    items.push({
      scope: ref.scope, kb_id: hit.kb_id, doc_id: String(hit.doc_id || '').slice(0, 512),
      title: String(hit.title || hit.file_name || '').slice(0, 300),
      section: String(hit.context_header || '').slice(0, 300), excerpt: hit.content.slice(0, 2400),
    });
    if (items.length === MAX_HITS) break;
  }
  if (!items.length && result.failed_backends?.length) throw new Error('Knowledge search unavailable');
  return { status: result.failed_backends?.length ? 'partial' : 'ok', items };
}

// Limit eager lookups on large selections. The remaining scopes are still pageable on demand.
async function inventory(rpc, refs) {
  const pages = await Promise.all(refs.slice(0, 4).map(async ref => {
    try {
      const page = await listDocuments(rpc, ref, { limit: Math.max(3, Math.floor(PAGE_SIZE / refs.length)) });
      return { scope: ref.scope, ...page };
    } catch {
      return { scope: ref.scope, total: null, status: 'unavailable', items: [] };
    }
  }));
  const complete = pages.length === refs.length && pages.every(p => p.total !== null);
  return { total: complete ? pages.reduce((n, page) => n + page.total, 0) : null, pages };
}

async function callKnowledgeTool(rpc, ref, name, args) {
  switch (name) {
    case 'list_selected_documents': return listDocuments(rpc, ref, args);
    case 'read_document': return readDocument(rpc, ref, args);
    case 'search_knowledge': return searchKnowledge(rpc, [ref], args.query.trim());
    default: throw new Error('Unknown knowledge tool');
  }
}

module.exports = { distinctScopes, searchKnowledge, inventory, callKnowledgeTool };
