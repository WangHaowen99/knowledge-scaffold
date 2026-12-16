// Synthetic backend declarations, documents and grants.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { accessKey, canDownload, canOpenOriginal, canRead, canShare, daOwner, hitSources, libraryForPage, readableHits, selectedSpace, supportsCreate } from '../src/permissions.ts';
import type { KnowledgeBase } from '../src/types.ts';

const dap = { id: 'dap', readonly: false, features: ['kbs.write'] };
const spaces = [{ space_id: 'dap_default', name: 'Demo' }, { space_id: 'dap_other', name: 'Other' }];

test('enterprise needs a writable DA backend with a current creation grant, personal works without spaces', () => {
  assert.equal(supportsCreate(dap, false), true);
  assert.equal(supportsCreate(dap, true), false);
  assert.equal(supportsCreate({ ...dap, spaces: [] }, true), false);
  assert.equal(supportsCreate({ ...dap, spaces }, true), true);
  assert.equal(supportsCreate({ ...dap, features: [], spaces }, true), false);
  assert.equal(supportsCreate({ ...dap, readonly: true, spaces }, true), false);
  assert.equal(supportsCreate({ ...dap, id: 'ojw', spaces }, true), false);
  assert.equal(supportsCreate({ ...dap, id: 'ojw', readonly: true }, false), false);
});

test('only one space is automatic and multiple spaces require an explicit still-valid choice', () => {
  assert.equal(selectedSpace(undefined, ''), undefined);
  assert.equal(selectedSpace([], 'dap_default'), undefined);
  assert.equal(selectedSpace([spaces[0]], ''), 'dap_default');
  assert.equal(selectedSpace(spaces, ''), undefined);
  assert.equal(selectedSpace(spaces, 'dap_other'), 'dap_other');
  assert.equal(selectedSpace(spaces, 'dap_revoked'), undefined);
});

test('per-document download grants override library defaults, older responses keep their behavior', () => {
  assert.equal(canDownload({ can_download: false }, true), false);
  assert.equal(canDownload({ can_download: true }, false), true);
  assert.equal(canDownload({}, false), false);
  assert.equal(canDownload({}, true), true);
});

const library = {
  id: 'dap_demo', backend: { id: 'dap', type: 'deepanalyze', label: 'DA' }, access: { role: 'viewer' },
  features: ['folders', 'wiki.read', 'views', 'uploads', 'ingest.file', 'ingest.text', 'documents.reprocess',
    'documents.delete', 'kbs.write', 'jobs', 'actions', 'folders.delete', 'settings', 'documents.file', 'documents.file.range'],
} as KnowledgeBase;

test('blind uploads and configuration leave no content or owner controls; metadata polling sees revocation', () => {
  const upload = libraryForPage({ ...library, access: { actions: ['upload', 'delete', 'update', 'download'] } }, true);
  assert.equal(canRead(upload), false);
  assert.deepEqual(upload.features, ['uploads', 'ingest.file', 'ingest.text']);
  const config = libraryForPage({ ...library, access: { actions: ['config'], role: 'viewer' } }, true);
  assert.deepEqual(config.features, ['kbs.write']);
  assert.equal(daOwner(config, true), false);
  assert.notEqual(accessKey(config), accessKey({ ...config, access: { role: 'viewer', actions: [] } }));
});

test('read, download, reprocessing and single-document deletion are separate; no action creates missing features', () => {
  for (const [action, feature] of [['update', 'documents.reprocess'], ['delete', 'documents.delete'], ['download', 'documents.file']] as const) {
    const kb = libraryForPage({ ...library, access: { role: 'viewer', actions: ['read', action] } }, true);
    assert.equal(canRead(kb), true);
    assert.deepEqual(kb.features, ['folders', 'wiki.read', 'views', feature, 'documents.file.range']);
    assert.deepEqual(libraryForPage({ ...kb, features: [] }, true).features, []);
  }
});

test('ownership requires enterprise DA; personal and old gateway capabilities are retained', () => {
  const owner = { ...library, access: { role: 'owner' } };
  assert.equal(daOwner(owner, true), true);
  assert.equal(canShare(owner, true), false);
  assert.equal(canShare({ ...owner, access: { role: 'owner', actions: ['read', 'config'] } }, true), true);
  assert.equal(daOwner(owner, false), false);
  assert.equal(libraryForPage(owner, false), owner);
  assert.equal(libraryForPage(library, true), library);
  const ojw = libraryForPage({ ...owner, backend: { id: 'ojw', type: 'ojw-knora', label: 'OJW' } }, true);
  assert.equal(daOwner(ojw, true), false);
  assert.equal(canOpenOriginal(ojw, { can_download: true }, false, true), false);
  assert.equal(canOpenOriginal(ojw, {}, true, false), true);
  assert.deepEqual(ojw.features, ['folders', 'wiki.read', 'views', 'documents.file', 'documents.file.range']);
  const restricted = libraryForPage({ ...ojw, access: { actions: ['read'] } }, true);
  assert.deepEqual(restricted.features, ['folders', 'wiki.read', 'views']);
});

test('snapshot identity changes with role and capabilities but not parsing progress', () => {
  const kb = { id: 'dap_demo', access: { role: 'reader' }, features: ['documents.file'] } as KnowledgeBase;
  assert.equal(accessKey(kb), accessKey({ ...kb, stats: { documents: 3 } } as KnowledgeBase));
  assert.notEqual(accessKey(kb), accessKey({ ...kb, access: { role: 'viewer' } }));
  assert.notEqual(accessKey(kb), accessKey({ ...kb, features: [] }));
  assert.notEqual(accessKey(kb), accessKey(null));
});

test('hit revalidation follows pagination, drops revoked IDs and retains read-only hits', async () => {
  const offsets: number[] = [];
  const allowed = await readableHits(['dap_one', 'dap_two', 'dap_revoked'], async (offset) => {
    offsets.push(offset);
    const items = offset ? [{ id: 'dap_two', can_download: false }] : [{ id: 'dap_one', can_download: true }];
    return { items, total: 2 };
  }, () => true);
  assert.deepEqual(offsets, [0, 1]);
  assert.deepEqual([...allowed], [['dap_one', true], ['dap_two', false]]);
  const wiki = hitSources({ chunk_type: 'wiki_page', doc_id: '', wiki_sources: ['dap_one', 'dap_revoked'] });
  assert.equal(wiki.every((id) => allowed.has(id)), false);
  assert.deepEqual(hitSources({ chunk_type: 'text', doc_id: 'dap_one' }), ['dap_one']);
});

test('repeated hits do not demand more pages, and a new search stops the previous reads', async () => {
  const firstPage = async (offset: number) => {
    assert.equal(offset, 0);
    return { items: [{ id: 'dap_one' }], total: 300 };
  };
  await readableHits(['dap_one', 'dap_one'], firstPage, () => true);
  let current = true;
  await readableHits(['dap_old'], async (offset) => {
    current = false;
    return firstPage(offset);
  }, () => current);
});
