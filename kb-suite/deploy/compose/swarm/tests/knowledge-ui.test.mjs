// Exercise the browser bridge without starting WorkSwarm or requiring a server.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../enterprise/knowledge_ui/kb-reader.js', import.meta.url), 'utf8');
const origin = 'https://example.org';
const assets = '/api/application-plugins/kb-manager/assets/';
const link = '#/kbs/ojw_kb/docs/ojw_doc?evidence=abc-123';

function setup(url = origin + assets + 'index.html') {
  const events = {};
  const nav = [];
  const pending = [];
  const frame = { contentDocument: { readyState: 'complete', URL: url }, contentWindow: { location: {} } };
  class Element {
    closest() { return this; }
    getAttribute() { return this.href; }
    hasAttribute() { return false; }
  }
  runInNewContext(source, {
    URL, Element, location: { origin }, performance: { now: () => 0 },
    CustomEvent: class { constructor(name, { detail }) { this.name = name; this.detail = detail; } },
    document: {
      addEventListener(type, listener) { events[type] = listener; },
      querySelector() { return frame; },
    },
    window: {
      dispatchEvent(event) { nav.push([event.name, event.detail]); },
      setTimeout(callback) { pending.push(callback); },
    },
  });
  function fire(href, label = href, type = 'click') {
    const target = Object.assign(new Element(), { href, textContent: label });
    if (href.startsWith('https://')) {
      const { protocol, search, hash, pathname } = new URL(href);
      Object.assign(target, { protocol, search, hash, pathname });
    }
    let prevented = false;
    events[type]({ target, type, preventDefault() { prevented = true; }, stopPropagation() {} });
    return { href: target.href, prevented };
  }
  return { fire, nav, frame, pending };
}

test('only a complete OJW reference opens the embedded reader', () => {
  const { fire, nav, frame } = setup();
  for (const href of [link + '&other=1', origin + '/' + link, link.replace('ojw_doc', 'x'), link + '/x']) {
    assert.equal(fire(href).prevented, false);
  }
  assert.deepEqual(nav, []);
  assert.equal(fire(link).prevented, true);
  assert.deepEqual(nav, [['jiuwen:nav', 'app:kb-manager']]);
  assert.equal(frame.contentWindow.location.hash, link);
});

test('another origin or another plugin never receives a citation', () => {
  for (const url of ['https://example.net' + assets, origin + '/other/']) {
    const { fire, frame } = setup(url);
    fire(link);
    assert.equal(frame.contentWindow.location.hash, undefined);
  }
});

test('during loading a later click supersedes the first one', () => {
  const { fire, frame, pending } = setup();
  frame.contentDocument.readyState = 'loading';
  fire(link);
  fire(link + 'b');
  frame.contentDocument.readyState = 'complete';
  pending.reverse().forEach(callback => callback());
  assert.equal(frame.contentWindow.location.hash, link + 'b');
});

test('remove only an unmatched Chinese closing delimiter from a bare URL', () => {
  const { fire } = setup();
  const base = origin + '/article';
  const label = base + '）';
  assert.equal(fire(new URL(label).href, label, 'pointerover').href, base);
  for (const [url, text] of [[label, '阅读'], [base + '（资料）'], [base + '?q=）'], [base + '#）']]) {
    const href = new URL(url).href;
    assert.equal(fire(href, text ?? url, 'focusin').href, href);
  }
});
