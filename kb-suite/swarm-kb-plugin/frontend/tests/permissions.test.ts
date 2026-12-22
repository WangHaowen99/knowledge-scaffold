// Synthetic backend declarations, documents and grants.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  accessKey, canDownload, canOpenOriginal, canRead, canShare, daOwner, hitSources, isManagedBackend,
  libraryConfigSchema, libraryForPage, managedOwner, readableHits, selectedSpace, supportsCreate,
} from '../src/permissions.ts';
import type { KnowledgeAction, KnowledgeBase } from '../src/types.ts';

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

test('DA ownership requires enterprise mode; older gateways retain library features but hide global settings', () => {
  const owner = { ...library, access: { role: 'owner' } };
  assert.equal(daOwner(owner, true), true);
  assert.equal(canShare(owner, true), false);
  assert.equal(canShare({ ...owner, access: { role: 'owner', actions: ['read', 'config'] } }, true), true);
  assert.equal(daOwner(owner, false), false);
  assert.equal(libraryForPage(owner, false), owner);
  const legacy = libraryForPage(library, true);
  assert.deepEqual(legacy.features, library.features?.filter((feature) => feature !== 'settings'));
  assert.equal(libraryForPage(legacy, true), legacy);
  const ojw = libraryForPage({ ...owner, backend: { id: 'ojw', type: 'ojw-knora', label: 'OJW' } }, true);
  assert.equal(daOwner(ojw, true), false);
  assert.equal(canOpenOriginal(ojw, { can_download: true }, false, true), false);
  assert.equal(canOpenOriginal(ojw, {}, true, false), true);
  assert.deepEqual(ojw.features, ['folders', 'wiki.read', 'views', 'documents.file', 'documents.file.range']);
  const restricted = libraryForPage({ ...ojw, access: { actions: ['read'] } }, true);
  assert.deepEqual(restricted.features, ['folders', 'wiki.read', 'views']);
});

const weknora = { id: 'weknora', type: 'weknora', label: 'WeKnora' };
const allActions: KnowledgeAction[] = ['read', 'download', 'upload', 'update', 'delete', 'config'];
const readable = ['folders', 'wiki.read', 'views', 'documents.file.range', 'documents.export'];
const uploads = ['uploads', 'ingest.file', 'ingest.text', 'ingest.url'];
const ownerOnly = ['actions', 'jobs', 'folders.delete', 'kbs.reprocess', 'documents.cancel', 'wiki.write', 'questions', 'profile'];
const features = [
  ...readable, ...uploads, 'documents.file', 'documents.reprocess', 'documents.delete', 'kbs.write', ...ownerOnly, 'settings',
];

function weknoraLibrary(actions: KnowledgeAction[], role = 'viewer'): KnowledgeBase {
  return { ...library, id: 'weknora_demo', backend: weknora, features, access: { role, actions } };
}

test('WeKnora creation requires its own writable spaces and rejects stale DA choices', () => {
  const backend = { ...dap, ...weknora };
  const targets = [{ space_id: 'space_a', name: 'A' }, { space_id: 'space_b', name: 'B' }];
  assert.equal(supportsCreate(backend, false), true);
  assert.equal(supportsCreate(backend, true), false);
  assert.equal(supportsCreate({ ...backend, spaces: [] }, true), false);
  assert.equal(supportsCreate({ ...backend, spaces: targets, readonly: true }, true), false);
  assert.equal(supportsCreate({ ...backend, spaces: targets, features: [] }, true), false);
  assert.equal(supportsCreate({ ...backend, spaces: targets }, true), true);
  assert.equal(selectedSpace([targets[0]], ''), 'space_a');
  assert.equal(selectedSpace(targets, 'dap_default'), undefined);
  assert.equal(selectedSpace(targets, 'space_b'), 'space_b');
});

test('only enterprise WeKnora owners with an actions list can share', () => {
  const owner = weknoraLibrary(allActions, 'owner');
  assert.equal(isManagedBackend(owner), true);
  assert.equal(managedOwner(owner, true), true);
  assert.equal(daOwner(owner, true), true);
  assert.equal(canShare(owner, true), true);
  assert.equal(managedOwner(owner, false), false);
  assert.equal(canShare(owner, false), false);
  assert.equal(canShare({ ...owner, access: { role: 'owner' } }, true), false);
  assert.equal(canShare(weknoraLibrary(allActions), true), false);
  assert.equal(managedOwner(weknoraLibrary(['config']), true), false);
  assert.equal(managedOwner(null, true), false);
});

test('WeKnora applies every action combination independently of ownership and matches DA', () => {
  for (const role of ['viewer', 'owner']) {
    for (let mask = 0; mask < 2 ** allActions.length; mask++) {
      const actions = allActions.filter((_, index) => mask & (1 << index));
      const kb = weknoraLibrary(actions, role);
      const page = libraryForPage(kb, true);
      const read = actions.includes('read');
      const expected = [
        ...(read ? readable : []),
        ...(actions.includes('upload') ? uploads : []),
        ...(read && actions.includes('download') ? ['documents.file'] : []),
        ...(read && actions.includes('update') ? ['documents.reprocess'] : []),
        ...(read && actions.includes('delete') ? ['documents.delete'] : []),
        ...(actions.includes('config') ? ['kbs.write'] : []),
        ...(read && role === 'owner' ? ownerOnly : []),
      ];
      assert.equal(canRead(page), read);
      assert.deepEqual(page.features, expected, JSON.stringify({ role, actions }));
      assert.deepEqual(libraryForPage({ ...kb, backend: library.backend }, true).features, expected);
    }
  }
  const reader = libraryForPage(weknoraLibrary(['read']), true);
  assert.equal(canOpenOriginal(reader, { can_download: true }, false, true), true);
  assert.deepEqual(libraryForPage({ ...weknoraLibrary(allActions, 'owner'), features: [] }, true).features, []);
});

test('enterprise exposes only the WeKnora library schema and hides global model settings even for owners', () => {
  const config_schema = { properties: {
    chunk_size: { type: 'integer', default: 512 },
    chunk_overlap: { type: 'integer', default: 64 },
    wiki_enabled: { type: 'boolean', default: false },
  } };
  const backend = { ...weknora, config_schema, settings_schema: { title: 'Models' } };
  assert.equal(libraryConfigSchema(backend, true), config_schema);
  assert.equal(libraryConfigSchema({ ...dap, config_schema }, true), null);
  assert.equal(libraryConfigSchema({ id: 'other', config_schema }, true), null);
  assert.equal(libraryConfigSchema(undefined, true), null);
  assert.equal(libraryConfigSchema({ ...dap, config_schema }, false), config_schema);
  assert.equal(libraryConfigSchema(backend, false), config_schema);
  const owner = weknoraLibrary(allActions, 'owner');
  assert.equal(libraryForPage(owner, true).features?.includes('settings'), false);
  assert.equal(libraryForPage({ ...owner, access: undefined }, true).features?.includes('settings'), false);
  assert.equal(libraryForPage(owner, false).features?.includes('settings'), true);
});

test('OJW stays read-only even with owner grants or a managed backend ID', () => {
  for (const id of ['ojw', 'weknora', 'dap']) {
    const backend = { id, type: 'ojw-knora', label: 'OJW' };
    const kb = { ...weknoraLibrary(allActions, 'owner'), backend };
    assert.equal(isManagedBackend(kb), false);
    assert.equal(managedOwner(kb, true), false);
    assert.equal(canShare(kb, true), false);
    assert.equal(supportsCreate({ ...dap, ...backend, spaces }, true), false);
    assert.deepEqual(libraryForPage(kb, true).features, [...readable, 'documents.file']);
  }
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
