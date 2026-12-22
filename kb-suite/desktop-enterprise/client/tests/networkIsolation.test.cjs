'use strict';

// All URLs and model settings in these tests are synthetic.
const assert = require('node:assert/strict');
const test = require('node:test');
const yaml = require('js-yaml');
const {
  configureChromiumNetworking,
  hardenSession,
  isAllowedRendererUrl,
} = require('../src/networkIsolation.cjs');
const { configurePrimary, PRIMARY_MODEL_ID } = require('../src/enterpriseModel.cjs');

test('configureChromiumNetworking disables system proxy discovery and remote Chromium DNS', () => {
  const switches = [];
  configureChromiumNetworking({
    appendSwitch(name, value) {
      switches.push([name, value]);
    },
  });
  assert.deepEqual(switches, [
    ['no-proxy-server', undefined],
    ['host-resolver-rules', 'MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost'],
  ]);
});

test('isAllowedRendererUrl permits only local documents before login and only the active sidecar port after login', () => {
  let port = 0;
  const getPort = () => port;

  assert.equal(isAllowedRendererUrl('file:///C:/app/src/login.html', getPort), true);
  assert.equal(isAllowedRendererUrl('data:image/png;base64,AA==', getPort), true);
  assert.equal(isAllowedRendererUrl('blob:http://127.0.0.1:18999/abc', getPort), true);
  assert.equal(isAllowedRendererUrl('http://127.0.0.1:18999/', getPort), false);
  assert.equal(isAllowedRendererUrl('ws://127.0.0.1:18999/ws', getPort), false);
  assert.equal(isAllowedRendererUrl('https://dictionary.example.org/en-us.bdic', getPort), false);
  assert.equal(isAllowedRendererUrl('http://proxy.example.org/wpad.dat', getPort), false);
  assert.equal(isAllowedRendererUrl('https://config.example.com/settings', getPort), false);
  assert.equal(isAllowedRendererUrl('https://service.example.net:5299/', getPort), false);

  port = 18999;
  assert.equal(isAllowedRendererUrl('http://127.0.0.1:18999/api/sessions', getPort), true);
  assert.equal(isAllowedRendererUrl('ws://127.0.0.1:18999/ws', getPort), true);
  assert.equal(isAllowedRendererUrl('http://127.0.0.1:5299/', getPort), false);
  assert.equal(isAllowedRendererUrl('http://localhost:18999/', getPort), false);
  assert.equal(isAllowedRendererUrl('https://127.0.0.1:18999/', getPort), false);
  assert.equal(isAllowedRendererUrl('https://service.example.net:5299/', getPort), false);
  assert.equal(isAllowedRendererUrl('not a url', getPort), false);
});

test('hardenSession disables spellchecker, forces direct proxy, and cancels non-local requests', async () => {
  const calls = [];
  let filterHandler = null;
  const fakeSession = {
    setSpellCheckerEnabled(value) { calls.push(['spell', value]); },
    setSpellCheckerLanguages(langs) { calls.push(['langs', langs]); },
    async setProxy(cfg) { calls.push(['proxy', cfg]); },
    webRequest: {
      onBeforeRequest(handler) { filterHandler = handler; },
    },
  };
  let port = 0;
  hardenSession(fakeSession, () => port);
  assert.deepEqual(calls, [
    ['spell', false],
    ['langs', []],
    ['proxy', { mode: 'direct' }],
  ]);
  assert.equal(typeof filterHandler, 'function');

  const check = (url) => {
    let result;
    filterHandler({ url }, (decision) => { result = decision; });
    return result;
  };
  assert.deepEqual(check('file:///app/login.html'), { cancel: false });
  assert.deepEqual(check('https://dictionary.example.org/fr.bdic'), { cancel: true });
  assert.deepEqual(check('http://127.0.0.1:18999/'), { cancel: true });

  port = 18999;
  assert.deepEqual(check('http://127.0.0.1:18999/'), { cancel: false });
  assert.deepEqual(check('https://service.example.net/'), { cancel: true });
});

test('configurePrimary disables bundled updater and online tokenizer downloads', () => {
  const factory = yaml.dump({
    models: {
      defaults: [{
        model_id: PRIMARY_MODEL_ID,
        is_default: true,
        model_client_config: { api_base: 'https://service.example.net/v1', api_key: '${API_TOKEN}', model_name: 'demo' },
      }],
    },
    updater: { enabled: true },
    context_engine: { enable_tiktoken_counter: false, tokenizer_offline: false },
  });
  const first = configurePrimary(factory, factory);
  const parsed = yaml.load(first);
  assert.equal(parsed.updater.enabled, false);
  assert.equal(parsed.context_engine.tokenizer_offline, true);
  assert.equal(configurePrimary(first, factory), first);
});
