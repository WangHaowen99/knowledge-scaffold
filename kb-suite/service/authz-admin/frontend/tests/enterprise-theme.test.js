// Synthetic window/document/MutationObserver tests for enterprise dual-theme sync.
import assert from 'node:assert/strict';
import test from 'node:test';
import { theme as antdTheme } from 'antd';
import {
  THEME_KEY,
  applyEnterpriseTheme,
  enterpriseAntdTheme,
  initEnterpriseTheme,
  resolveEnterpriseTheme,
  subscribeEnterpriseTheme,
} from '../src/enterprise/theme.js';

function createFakeDoc(initialAttr = null) {
  const attrs = new Map();
  if (initialAttr !== null) attrs.set('data-theme', initialAttr);
  const style = {};
  return {
    documentElement: {
      style,
      getAttribute(name) {
        return attrs.has(name) ? attrs.get(name) : null;
      },
      setAttribute(name, value) {
        attrs.set(name, String(value));
      },
      removeAttribute(name) {
        attrs.delete(name);
      },
    },
  };
}

function createFakeStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem(key) {
      return store.has(key) ? store.get(key) : null;
    },
    setItem(key, value) {
      store.set(key, String(value));
    },
    removeItem(key) {
      store.delete(key);
    },
  };
}

test('resolveEnterpriseTheme reads same-origin parent data-theme and disambiguates absent attribute via storage', () => {
  // Parent explicitly light
  const lightParentDoc = createFakeDoc('light');
  const winLight = {
    localStorage: createFakeStorage({ [THEME_KEY]: 'dark' }),
    parent: { document: lightParentDoc, localStorage: createFakeStorage({ [THEME_KEY]: 'light' }) },
  };
  assert.equal(resolveEnterpriseTheme(winLight), 'light');

  // Manager dark mode removes data-theme on parent and writes localStorage.theme = 'dark'
  const darkParentDoc = createFakeDoc(null);
  const winDark = {
    localStorage: createFakeStorage({ [THEME_KEY]: 'dark' }),
    parent: { document: darkParentDoc, localStorage: createFakeStorage({ [THEME_KEY]: 'dark' }) },
  };
  assert.equal(resolveEnterpriseTheme(winDark), 'dark');

  // Parent without data-theme and empty storage defaults to light (before Manager init script)
  const freshParentDoc = createFakeDoc(null);
  const winFresh = {
    localStorage: createFakeStorage({}),
    parent: { document: freshParentDoc, localStorage: createFakeStorage({}) },
  };
  assert.equal(resolveEnterpriseTheme(winFresh), 'light');

  // Standalone window falls back to own localStorage
  const standaloneDark = { localStorage: createFakeStorage({ [THEME_KEY]: 'dark' }) };
  standaloneDark.parent = standaloneDark;
  assert.equal(resolveEnterpriseTheme(standaloneDark), 'dark');

  const standaloneDefault = { localStorage: createFakeStorage({}) };
  standaloneDefault.parent = standaloneDefault;
  assert.equal(resolveEnterpriseTheme(standaloneDefault), 'light');

  // Cross-origin parent throws on document access and falls back cleanly
  const crossOrigin = {
    localStorage: createFakeStorage({ [THEME_KEY]: 'dark' }),
    parent: {
      get document() {
        throw new Error('Blocked a frame from accessing a cross-origin frame.');
      },
    },
  };
  assert.equal(resolveEnterpriseTheme(crossOrigin), 'dark');
});

test('initEnterpriseTheme and applyEnterpriseTheme set data-theme and colorScheme on documentElement', () => {
  const doc = createFakeDoc(null);
  const win = { localStorage: createFakeStorage({ [THEME_KEY]: 'dark' }) };
  win.parent = win;
  assert.equal(initEnterpriseTheme(win, doc), 'dark');
  assert.equal(doc.documentElement.getAttribute('data-theme'), 'dark');
  assert.equal(doc.documentElement.style.colorScheme, 'dark');

  assert.equal(applyEnterpriseTheme('light', doc), 'light');
  assert.equal(doc.documentElement.getAttribute('data-theme'), 'light');
  assert.equal(doc.documentElement.style.colorScheme, 'light');
});

test('subscribeEnterpriseTheme reacts immediately to parent data-theme MutationObserver and storage events', () => {
  const parentDoc = createFakeDoc('light');
  const childDoc = createFakeDoc(null);
  const storage = createFakeStorage({ [THEME_KEY]: 'light' });
  const listeners = new Map();
  let observerCallback = null;
  let observedTarget = null;
  let observedOptions = null;
  let disconnected = false;

  class FakeMutationObserver {
    constructor(cb) {
      observerCallback = cb;
    }
    observe(target, options) {
      observedTarget = target;
      observedOptions = options;
    }
    disconnect() {
      disconnected = true;
    }
  }

  const win = {
    localStorage: storage,
    parent: { document: parentDoc, localStorage: storage },
    MutationObserver: FakeMutationObserver,
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    removeEventListener(type, fn) {
      if (listeners.get(type) === fn) listeners.delete(type);
    },
  };

  const changes = [];
  const unsubscribe = subscribeEnterpriseTheme((mode) => changes.push(mode), win, childDoc);

  assert.equal(childDoc.documentElement.getAttribute('data-theme'), 'light');
  assert.equal(observedTarget, parentDoc.documentElement);
  assert.deepEqual(observedOptions, { attributes: true, attributeFilter: ['data-theme'] });

  // Simulate Manager ThemeToggle switching to dark: writes localStorage + removes parent data-theme
  storage.setItem(THEME_KEY, 'dark');
  parentDoc.documentElement.removeAttribute('data-theme');
  observerCallback();
  assert.deepEqual(changes, ['dark']);
  assert.equal(childDoc.documentElement.getAttribute('data-theme'), 'dark');
  assert.equal(childDoc.documentElement.style.colorScheme, 'dark');

  // Redundant mutation without state change does not re-notify
  observerCallback();
  assert.deepEqual(changes, ['dark']);

  // Simulate Manager ThemeToggle switching back to light via storage + data-theme='light'
  storage.setItem(THEME_KEY, 'light');
  parentDoc.documentElement.setAttribute('data-theme', 'light');
  listeners.get('storage')({ key: THEME_KEY });
  assert.deepEqual(changes, ['dark', 'light']);
  assert.equal(childDoc.documentElement.getAttribute('data-theme'), 'light');

  // Unrelated storage key does not trigger change
  listeners.get('storage')({ key: 'other_key' });
  assert.deepEqual(changes, ['dark', 'light']);

  unsubscribe();
  assert.equal(disconnected, true);
  assert.equal(listeners.has('storage'), false);
});

test('enterpriseAntdTheme switches Ant Design algorithm and brand palette between light and dark', () => {
  const light = enterpriseAntdTheme('light');
  const dark = enterpriseAntdTheme('dark');
  assert.equal(light.algorithm, antdTheme.defaultAlgorithm);
  assert.equal(dark.algorithm, antdTheme.darkAlgorithm);
  assert.equal(light.token.colorPrimary, '#0a59f7');
  assert.equal(dark.token.colorBgContainer, '#171f30');
  assert.notEqual(light.token.colorBgLayout, dark.token.colorBgLayout);
});
