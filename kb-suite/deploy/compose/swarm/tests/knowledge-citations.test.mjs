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

async function setup(claim, {
  original = source, candidate = next, hits = [hit], href = link, cells, failures = [], delayed = false,
} = {}) {
  const calls = [];
  const attributes = {};
  const events = {};
  let button;
  const a = {
    dataset: {}, isConnected: true, href, claim,
    after(node) { button = node; node.previousElementSibling = a; },
    getAttribute() { return this.href; },
    setAttribute(name, value) { attributes[name] = value; },
    removeAttribute(name) { delete attributes[name]; },
    closest() { return block; },
  };
  const block = { cells, querySelectorAll: () => [a] };
  a.parentElement = block;
  const window = {
    addEventListener(name, listener) { events[name] = listener; },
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
  const rpc = window.workswarmEnterpriseKnowledgeRpc;
  if (delayed) delete window.workswarmEnterpriseKnowledgeRpc;
  let scheduled;
  let sockets = 0;
  runInNewContext(script, {
    URL, location: { origin: 'https://example.org' },
    WebSocket: class { constructor() { sockets++; throw new Error('unexpected local transport'); } },
    window, AbortSignal, setTimeout: callback => { scheduled = callback; return 1; },
    MutationObserver: class { observe() {} },
    document: {
      currentScript: { hasAttribute: name => name === 'data-kb-enterprise' },
      createElement: tag => {
        assert.equal(tag, 'button');
        return { dataset: {}, setAttribute() {}, remove() { button = undefined; } };
      },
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
  return {
    a, calls, attributes, window, sockets: () => sockets,
    open: () => window.workswarmResolveKnowledgeCitation(a),
    search: () => {
      assert.ok(button);
      return window.workswarmResolveKnowledgeCitation(a, button);
    },
    async ready(request = rpc) {
      window.workswarmEnterpriseKnowledgeRpc = request;
      events['workswarm:knowledge-rpc-ready']();
      scheduled();
      await tick();
    },
  };
}

test('check units, grouped decimals and year, ignoring years in the cited file name', async () => {
  const ok = await setup('2025 年共 13,000 台，增长 4.8％【2024年附表】');
  assert.equal(ok.open(), link);
  assert.equal(ok.calls.length, 1);
  for (const claim of ['2024 年 13000台', '13000件', '4.81%', '-4.8%']) {
    const { a } = await setup(claim);
    assert.match(a.dataset.kbCheck, /数值未核实/);
  }
});

test('compares equivalent quantities exactly across scales, signs and decimal precision', async () => {
  for (const [claim, text] of [
    ['设备 13000 台', '1.3万台'], ['4.8％', '4.80%'], ['−1.20万件', '-12000件'],
    ['1万亿元', '10000亿元'], ['0.0001万台', '1台'], ['9007199254740993台', '9007199254740993.00台'],
  ]) {
    const { open, calls } = await setup(claim, { original: { ...source, text } });
    assert.equal(open(), link, claim);
    assert.equal(calls.length, 1);
  }
  for (const text of ['9007199254740992台', '9007199254740993件', '-9007199254740993台']) {
    const { a } = await setup('9007199254740993台', { original: { ...source, text } });
    assert.match(a.dataset.kbCheck, /数值未核实/);
  }
});

test('limits the claim to a nearby clause or table cell and retains its explicit year', async () => {
  for (const [claim, text] of [
    ['旧值20台。新值13000台。', '13000台'], ['去年20台，今年13000台', '13000台'],
    ['20台，13000台', '13000台'], ['20台，300台', '300台'],
  ]) {
    const { open } = await setup(claim, { original: { ...source, text } });
    assert.equal(open(), link, claim);
  }
  for (const cells of [['20台', '13000台'], ['20台', '13000台', '来源'], ['20台', '13000台', '']]) {
    assert.equal((await setup(cells.join(''), { cells })).open(), link);
  }
  const wrongYear = await setup('2024年共 1.3 万台，增长 4.8%');
  assert.match(wrongYear.a.dataset.kbCheck, /数值未核实/);
  const dated = await setup('', { cells: ['2024年', '13000台', ''] });
  assert.match(dated.a.dataset.kbCheck, /数值未核实/);
});

test('opening an unverified quantity rechecks the original without searching or removing the warning', async () => {
  const { open, calls, attributes, a } = await setup('合计16200台');
  assert.equal(attributes['aria-disabled'], undefined);
  assert.match(attributes['aria-label'], /查看原引用/);
  assert.equal(await open(), link);
  assert.deepEqual(calls.map(c => c.method), ['evidence.get', 'evidence.get']);
  assert.match(a.dataset.kbCheck, /数值未核实/);
});

test('both warning actions recheck access, anchor and original version before any navigation', async () => {
  for (const action of ['open', 'search']) {
    for (const change of [{ historical: true }, { version_id: 'new' }, { build_id: 'new' },
      { doc_id: 'other' }, { anchor_id: 'other' }, { denied: true }]) {
      const original = { ...source };
      const failures = [];
      const ui = await setup('3200件', { original, failures });
      if (change.denied) failures.push(403);
      else Object.assign(original, change);
      assert.equal(await ui[action](), undefined);
      assert.equal(ui.attributes['aria-disabled'], 'true');
      assert.deepEqual(ui.calls.map(c => c.method), ['evidence.get', 'evidence.get']);
    }
  }
});

test('late enterprise initialization rechecks unchanged citations without opening a local socket', async () => {
  const ui = await setup('13000台', { delayed: true });
  assert.match(ui.a.dataset.kbCheck, /点击重试/);
  assert.equal(ui.sockets(), 0);
  await ui.ready();
  assert.equal(ui.open(), link);
  await ui.ready();
  assert.equal(ui.calls.length, 1);
  assert.equal(ui.sockets(), 0);
});

test('a replacement enterprise bridge invalidates cached decisions and late responses', async () => {
  const ui = await setup('13000台');
  assert.equal(ui.open(), link);
  let complete;
  await ui.ready(() => new Promise(resolve => { complete = resolve; }));
  await ui.ready(async () => ({ ok: false, status: 403 }));
  complete({ ok: true, json: async () => ({ result: source }) });
  await tick();
  assert.equal(ui.open(), undefined);
  assert.equal(ui.attributes['aria-disabled'], 'true');
  assert.equal(ui.sockets(), 0);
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
  const { a, calls, search } = await setup('请核对 3200 件');
  assert.equal(calls.length, 1);
  assert.equal(await search(), link.replace('old', 'next'));
  assert.equal(a.href, link);
  assert.match(a.dataset.kbCheck, /数值未核实/);
  assert.deepEqual(calls.map(x => x.method), ['evidence.get', 'evidence.get', 'search', 'evidence.get']);
  assert.equal(calls[2].params.query, '3200件');
  assert.deepEqual([...calls[2].params.kb_ids], ['ojw_k']);
});

test('invalid alternatives never open and the verified original remains separately accessible', async () => {
  for (const options of [
    { hits: [] }, { hits: [{ ...hit, anchor_id: source.anchor_id }] },
    { hits: [hit, hit] }, { hits: [{ ...hit, doc_id: 'ojw_other' }] },
    { hits: [{ ...hit, anchor_id: 'ojw_d:ev:next&other' }] },
    { candidate: null }, { candidate: { ...next, text: '320件' } },
    { candidate: { ...next, version_id: 'changed' } }, { candidate: { ...next, build_id: 'changed' } },
  ]) {
    const { open, search, attributes } = await setup('3200件', options);
    assert.equal(await search(), undefined);
    assert.match(attributes['aria-label'], /未找到唯一匹配段落/);
    assert.equal(attributes['aria-disabled'], undefined);
    assert.equal(await open(), link);
  }
});

test('an edited reply must be checked again before a click and cannot use a stale lookup', async () => {
  const { a, open, search } = await setup('13000台');
  a.claim = '3200件';
  assert.equal(open(), undefined);
  await tick();
  const pending = search();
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
    await mismatch.search();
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
  const { a, open, calls, search } = await setup('3200件', { failures: [null, null, 502] });
  assert.equal(await search(), undefined);
  assert.match(a.dataset.kbCheck, /点击重试/);
  assert.equal(open(), undefined);
  await tick();
  assert.equal(calls.at(-1).method, 'evidence.get');
  assert.equal(await search(), link.replace('old', 'next'));
});
