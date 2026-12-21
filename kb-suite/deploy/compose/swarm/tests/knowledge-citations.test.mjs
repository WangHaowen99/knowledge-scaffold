// Real asset, synthetic rendered markdown and an authenticated host RPC stub.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const script = readFileSync(new URL('../enterprise/knowledge_ui/kb-citations.js', import.meta.url), 'utf8');
const link = '#/kbs/ojw_k/docs/ojw_d?evidence=old';
const source = {
  title: '2025年设备报告', text: '2025年设备13000台，增长4.8%。',
  anchor_id: 'ojw_d:ev:old', kb_id: 'ojw_k', doc_id: 'ojw_d', version_id: 'v', build_id: 'b', historical: false,
};
const next = { ...source, anchor_id: 'ojw_d:ev:next', text: '耗材3200件' };
const hit = { ...next, content: next.text };
const tick = () => new Promise(resolve => setImmediate(resolve));

async function setup(claim, { original = source, candidate = next, hits = [hit], href = link, cells, failures = [] } = {}) {
  const calls = [];
  const attributes = {};
  const a = {
    dataset: {}, isConnected: true, href, claim,
    getAttribute() { return this.href; },
    setAttribute(name, value) { attributes[name] = value; },
    removeAttribute(name) { delete attributes[name]; },
    closest() { return block; },
  };
  const block = { cells, querySelectorAll: () => [a] };
  a.parentElement = block;
  const window = {
    async workswarmEnterpriseKnowledgeRpc(method, params) {
      calls.push({ method, params });
      if (failures.length) {
        const status = failures.shift();
        if (status === 0) throw new Error('disconnected');
        if (status) return { ok: false, status };
      }
      const result = method === 'search' ? { items: hits } :
        params.anchor_id === source.anchor_id ? original : candidate;
      return { ok: Boolean(result), json: async () => ({ result }) };
    },
  };
  let scheduled;
  runInNewContext(script, {
    window, AbortSignal, setTimeout: callback => { scheduled = callback; return 1; },
    MutationObserver: class { observe() {} },
    document: {
      querySelectorAll: () => [block],
      createRange: () => ({
        selectNodeContents() {}, setEndBefore() {}, toString: () => a.claim,
        commonAncestorContainer: block,
        cloneContents: () => ({ childNodes: cells.map(textContent => ({ textContent })) }),
      }),
    },
  });
  scheduled();
  await tick();
  return { a, calls, attributes, open: () => window.workswarmResolveKnowledgeCitation(a) };
}

test('check units, grouped decimals and year, ignoring years in the cited file name', async () => {
  const ok = await setup('2025 年共 13,000 台，增长 4.8％【2024年附表】');
  assert.equal(ok.open(), link);
  assert.equal(ok.calls.length, 1);
  for (const claim of ['2024 年 13000台', '13000件', '4.81%', '-4.8%']) {
    const { a } = await setup(claim);
    assert.match(a.dataset.kbCheck, /原引用不符/);
  }
});

test('distinct providers, prose and URLs do not start numeric lookups', async () => {
  for (const [claim, href] of [['描述', link], ['5台', link.replace('ojw_k', 'wk_k')],
    ['5台', link.replace('ojw_d', 'dap_d')], ['5台', link + '&other=1']]) {
    const { calls } = await setup(claim, { href });
    assert.equal(calls.length, 0);
  }
});

test('denied and mismatched identities never open or search', async () => {
  for (const original of [null, { ...source, kb_id: 'ojw_other' }, { ...source, doc_id: 'ojw_x' },
    { ...source, anchor_id: 'other' }]) {
    const { attributes, calls, open } = await setup('13000台', { original });
    assert.equal(await open(), undefined);
    assert.equal(attributes['aria-disabled'], 'true');
    assert.equal(calls.length, 1);
  }
});

test('manual recovery checks one alternative in the original version and preserves the original link', async () => {
  const { a, calls, open } = await setup('请核对 3200 件');
  assert.equal(calls.length, 1);
  assert.equal(await open(), link.replace('old', 'next'));
  assert.equal(a.href, link);
  assert.match(a.dataset.kbCheck, /原引用不符/);
  assert.deepEqual(calls.map(x => x.method), ['evidence.get', 'evidence.get', 'search', 'evidence.get']);
  assert.equal(calls[2].params.query, '3200件');
  assert.deepEqual([...calls[2].params.kb_ids], ['ojw_k']);
});

test('stale, ambiguous, cross-document or unsupported alternatives fail closed', async () => {
  for (const options of [
    { hits: [hit, hit] }, { hits: [{ ...hit, doc_id: 'ojw_other' }] },
    { hits: [{ ...hit, anchor_id: 'ojw_d:ev:next&other' }] },
    { original: { ...source, historical: true } },
    { candidate: null }, { candidate: { ...next, text: '320件' } },
    { candidate: { ...next, version_id: 'changed' } }, { candidate: { ...next, build_id: 'changed' } },
  ]) {
    const { open, attributes } = await setup('3200件', options);
    assert.equal(await open(), undefined);
    assert.equal(attributes['aria-disabled'], 'true');
  }
});

test('an edited reply must be checked again before a click and cannot use a stale lookup', async () => {
  const { a, open } = await setup('13000台');
  a.claim = '3200件';
  assert.equal(open(), undefined);
  await tick();
  const pending = open();
  a.href = link + 'x';
  assert.equal(await pending, undefined);
});

test('a historical or unversioned original is blocked even when its quantities match', async () => {
  for (const fields of [{ historical: true }, { version_id: null }, { build_id: '' }]) {
    const { a, open, calls } = await setup('13000台', { original: { ...source, ...fields } });
    assert.equal(open(), undefined);
    assert.match(a.dataset.kbCheck, /版本已变化/);
    assert.equal(calls.length, 1);
  }
});

test('table columns keep year, grouped quantities and search values separate', async () => {
  for (const quantity of ['320件', '3200件', '3,200件']) {
    const cells = ['2025', quantity, ''];
    const ok = await setup(cells.join(''), { cells, original: { ...source, text: quantity } });
    assert.equal(ok.open(), link);
    const mismatch = await setup(cells.join(''), { cells });
    await mismatch.open();
    assert.equal(mismatch.calls[2].params.query, quantity.replace(',', ''));
  }
});

test('temporary failures can be retried without opening unchecked links or duplicating requests', async () => {
  for (const status of [0, 408, 429, 503]) {
    const { a, open, calls } = await setup('13000台', { failures: [status] });
    assert.match(a.dataset.kbCheck, /点击重试/);
    assert.equal(open(), undefined);
    assert.equal(open(), undefined);
    await tick();
    assert.equal(open(), link);
    assert.deepEqual(calls.map(call => call.method), ['evidence.get', 'evidence.get']);
  }
});

test('authorization failures and missing evidence stay disabled', async () => {
  for (const status of [401, 403, 404]) {
    const { a, open, attributes, calls } = await setup('13000台', { failures: [status] });
    assert.equal(open(), undefined);
    assert.equal(attributes['aria-disabled'], 'true');
    assert.equal(a.dataset.kbLocate, undefined);
    assert.equal(calls.length, 1);
  }
});

test('retry after interrupted recovery rechecks the original before another search', async () => {
  const { a, open, calls } = await setup('3200件', { failures: [null, null, 502] });
  assert.equal(await open(), undefined);
  assert.match(a.dataset.kbCheck, /点击重试/);
  assert.equal(open(), undefined);
  await tick();
  assert.equal(calls.at(-1).method, 'evidence.get');
  assert.equal(await open(), link.replace('old', 'next'));
});
