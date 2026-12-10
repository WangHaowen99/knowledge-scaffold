import assert from 'node:assert/strict';
import { test } from 'node:test';
import { allEntryPages } from '../src/pages/studio/entryPages.js';

test('rules after the first 200 remain searchable and available to relation pickers', async () => {
  const entries = Array.from({ length: 289 }, (_, i) => ({ id: `rule:rule_${i + 1}` }));
  const seen = [];
  const result = await allEntryPages(async ({ cursor, limit }) => {
    seen.push(cursor);
    const offset = cursor ? Number(cursor) : 0;
    return { items: entries.slice(offset, offset + limit), next_cursor: offset ? null : '200', counts: { all: 289 } };
  });
  assert.equal(result.items.length, 289);
  assert.ok(result.items.some((entry) => entry.id === 'rule:rule_227'));
  assert.deepEqual(seen, [undefined, '200']);
});

test('pagination failure does not silently return a partial list', async () => {
  await assert.rejects(allEntryPages(async ({ cursor }) => {
    if (cursor) throw new Error('unavailable');
    return { items: [{ id: 'rule:first' }], next_cursor: 'next' };
  }), /unavailable/);
});

test('a repeated cursor cannot cause an endless fetch loop', async () => {
  await assert.rejects(allEntryPages(async () => ({ items: [], next_cursor: 'same' })), /分页未前进/);
});
