import assert from 'node:assert/strict';
import { test } from 'node:test';
import { wikiRequests } from '../src/wikiRefresh.ts';

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

test('an older refresh of the same Wiki filter cannot overwrite newer status and pages', async () => {
  const requests = wikiRequests();
  const key = 'synthetic-kb|all|';
  requests.select(key);
  let shown = { processing: 2, pages: ['initial'] };
  const read = async (response: Promise<typeof shown>) => {
    const isCurrent = requests.begin(key);
    const next = await response;
    if (isCurrent()) shown = next;
  };
  const old = deferred<typeof shown>();
  const fresh = deferred<typeof shown>();
  const pending = [read(old.promise), read(fresh.promise)];
  fresh.resolve({ processing: 0, pages: ['completed'] });
  await pending[1];
  old.resolve({ processing: 1, pages: ['outdated'] });
  await pending[0];
  assert.deepEqual(shown, { processing: 0, pages: ['completed'] });
});

test('typing and switching back invalidate the old filter before its delayed search starts', () => {
  const requests = wikiRequests();
  requests.select('synthetic-kb|all|');
  const old = requests.begin('synthetic-kb|all|');
  requests.select('synthetic-kb|all|query');
  assert.equal(old(), false);
  assert.equal(requests.selected('synthetic-kb|all|'), false);
  requests.select('synthetic-kb|all|');
  assert.equal(old(), false, 'returning to the same filter cannot revive its old response');
  const fresh = requests.begin('synthetic-kb|all|');
  assert.equal(fresh(), true);
  assert.equal(requests.begin('synthetic-kb|all|query')(), false);
  assert.equal(fresh(), true, 'a stale delayed search cannot supersede the current refresh');
  requests.invalidate();
  assert.equal(fresh(), false);
});
