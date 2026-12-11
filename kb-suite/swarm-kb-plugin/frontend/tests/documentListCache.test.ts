import assert from 'node:assert/strict';
import { test } from 'node:test';
import { DocumentListCache, documentListKey } from '../src/documentListCache.ts';
import type { DocumentItem } from '../src/types.ts';

test('returning to a folder restores the matching query within its workspace', () => {
  const pages = new DocumentListCache();
  const key = documentListKey('kb-a', 'folder', 'sample', '', true);
  const page = { items: [{ id: 'doc-a' } as DocumentItem], total: 1 };
  pages.set(key, page);
  assert.equal(pages.get(documentListKey('kb-a', 'folder', ' sample ', '', true)), page);
  for (const other of [
    documentListKey('kb-b', 'folder', 'sample', '', true),
    documentListKey('kb-a', '', 'sample', '', true),
    documentListKey('kb-a', 'folder', 'sample', 'failed', true),
    documentListKey('kb-a', 'folder', 'sample', '', false),
  ]) assert.equal(pages.get(other), undefined);
  assert.equal(new DocumentListCache().get(key), undefined);
});

test('deleting a document updates all views containing it and retains the other documents', () => {
  const pages = new DocumentListCache();
  const first = { id: 'first' } as DocumentItem;
  const second = { id: 'second' } as DocumentItem;
  pages.set('folder', { items: [first, second], total: 10 });
  pages.set('search', { items: [first], total: 1 });
  pages.removeDocument(first.id);
  assert.deepEqual(pages.get('folder'), { items: [second], total: 9 });
  assert.deepEqual(pages.get('search'), { items: [], total: 0 });
});
