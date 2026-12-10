import assert from 'node:assert/strict';
import test from 'node:test';
import { bindFileDrop, FILE_DRAG_IDLE_MS } from '../src/pages/workbench/fileDrop.js';

class Surface extends EventTarget {
  nodeType = 1;
  constructor(parent = null, material = false) { super(); this.parent = parent; this.material = material; }
  contains(node) { return node === this || !!node?.parent && this.contains(node.parent); }
  closest(selector) {
    return selector === '[data-material-drop]' && this.material ? this : this.parent?.closest(selector);
  }
}

function setup(environment = {}) {
  const win = environment.win || new EventTarget();
  const timers = new Map();
  let seq = 0;
  if (!win.setTimeout) win.setTimeout = (fn, delay) => { timers.set(++seq, { fn, delay }); return seq; };
  if (!win.clearTimeout) win.clearTimeout = (id) => timers.delete(id);
  const doc = environment.doc || new EventTarget();
  doc.defaultView = win;
  doc.visibilityState = 'visible';
  const root = new Surface();
  root.ownerDocument = doc;
  const states = [], uploads = [];
  const unbind = bindFileDrop(root, { onActive: (active) => states.push(active), onFiles: (files) => uploads.push(files) });
  return { root, win, doc, timers, states, uploads, unbind };
}

function eventAt(surface, type, { target = surface, files = true, ...fields } = {}) {
  const event = new Event(type, { cancelable: true });
  Object.entries({ target, dataTransfer: { types: files ? ['Files'] : ['text/plain'], files: [] }, ...fields })
    .forEach(([key, value]) => Object.defineProperty(event, key, { value }));
  surface.dispatchEvent(event);
  return event;
}

test('only file dragover opens the mask, and descendant leave clears it when exiting', () => {
  const s = setup(), child = new Surface(s.root), otherChild = new Surface(s.root);
  assert.equal(eventAt(s.root, 'dragover', { files: false }).defaultPrevented, false);
  assert.deepEqual(s.states, []);
  assert.equal(eventAt(s.root, 'dragover', { target: child }).defaultPrevented, true);
  assert.deepEqual(s.states, [true]);
  eventAt(s.root, 'dragleave', { target: child, relatedTarget: otherChild });
  assert.deepEqual(s.states, [true]);
  eventAt(s.root, 'dragleave', { target: child, relatedTarget: new Surface() });
  assert.deepEqual(s.states, [true, false]);
  assert.equal(s.timers.size, 0);
  s.unbind();
});

test('drop delivers actual files exactly once to the owning workbench', () => {
  const a = setup(), b = setup();
  const files = [{ name: 'synthetic-material.md' }];
  eventAt(a.root, 'dragover');
  eventAt(a.win, 'drop', { target: a.root });
  const dropped = eventAt(a.root, 'drop', { dataTransfer: { types: ['Files'], files } });
  assert.equal(dropped.defaultPrevented, true);
  assert.deepEqual(a.states, [true, false]);
  assert.deepEqual(a.uploads, [files]);
  assert.deepEqual(b.uploads, []);
  assert.deepEqual(b.states, []);
  a.unbind(); b.unbind();
});

test('two projects in one window keep their drag state and file callbacks isolated', () => {
  const win = new EventTarget(), doc = new EventTarget();
  const a = setup({ win, doc }), b = setup({ win, doc });
  const files = [{ name: 'synthetic-project-b.md' }];

  eventAt(a.root, 'dragover');
  // Moving the browser drag into project B clears A's local mask.
  eventAt(win, 'dragover', { target: b.root });
  eventAt(b.root, 'dragover');
  eventAt(win, 'drop', { target: b.root });
  eventAt(b.root, 'drop', { dataTransfer: { types: ['Files'], files } });

  assert.deepEqual(a.states, [true, false]);
  assert.deepEqual(a.uploads, []);
  assert.deepEqual(b.states, [true, false]);
  assert.deepEqual(b.uploads, [files]);
  a.unbind(); b.unbind();
});

test('a nested material upload target hides the mask and never sends files to the composer', () => {
  const s = setup(), material = new Surface(s.root, true), icon = new Surface(material);
  eventAt(s.root, 'dragover');
  eventAt(s.win, 'dragover', { target: icon });
  assert.deepEqual(s.states, [true, false]);
  const drop = eventAt(s.root, 'drop', { target: icon, dataTransfer: { types: ['Files'], files: [{ name: 'synthetic.md' }] } });
  assert.deepEqual(s.states, [true, false]);
  assert.deepEqual(s.uploads, []);
  assert.equal(drop.defaultPrevented, false);
  s.unbind();
});

test('window cancellation, lost focus and hidden page all clear without uploading', () => {
  for (const type of ['dragend', 'blur', 'pagehide', 'drop']) {
    const s = setup();
    eventAt(s.root, 'dragover');
    eventAt(s.win, type);
    assert.deepEqual(s.states, [true, false], type);
    assert.equal(s.timers.size, 0);
    assert.deepEqual(s.uploads, []);
    s.unbind();
  }
  const s = setup();
  eventAt(s.root, 'dragover');
  eventAt(s.doc, 'visibilitychange');
  assert.deepEqual(s.states, [true]);
  s.doc.visibilityState = 'hidden';
  eventAt(s.doc, 'visibilitychange');
  assert.deepEqual(s.states, [true, false]);
  s.unbind();
});

test('Escape cancels only an active file drag so it cannot interrupt a command', () => {
  const s = setup();
  assert.equal(eventAt(s.win, 'keydown', { key: 'Escape' }).defaultPrevented, false);
  eventAt(s.root, 'dragover');
  assert.equal(eventAt(s.win, 'keydown', { key: 'Enter' }).defaultPrevented, false);
  assert.equal(eventAt(s.win, 'keydown', { key: 'Escape' }).defaultPrevented, true);
  assert.deepEqual(s.states, [true, false]);
  s.unbind();
});

test('drag events outside the workbench only cancel its mask', () => {
  const s = setup();
  eventAt(s.win, 'dragover');
  assert.deepEqual(s.states, []);
  eventAt(s.root, 'dragover');
  eventAt(s.win, 'dragover', { target: new Surface() });
  assert.deepEqual(s.states, [true, false]);
  s.unbind();
});

test('external drag with no final browser event times out; dragover renews the deadline', () => {
  const s = setup();
  eventAt(s.root, 'dragover');
  const oldId = [...s.timers.keys()][0];
  eventAt(s.root, 'dragover');
  assert.equal(s.timers.has(oldId), false);
  assert.equal(s.timers.size, 1);
  const idle = [...s.timers.values()][0];
  assert.equal(idle.delay, FILE_DRAG_IDLE_MS);
  idle.fn();
  assert.deepEqual(s.states, [true, false]);
  assert.deepEqual(s.uploads, []);
  s.unbind();
});

test('scope cleanup unregisters all listeners and a new project starts with no mask', () => {
  const s = setup();
  eventAt(s.root, 'dragover');
  s.unbind();
  assert.deepEqual(s.states, [true, false]);
  const other = [];
  const clean = bindFileDrop(s.root, { onActive: (value) => other.push(value), onFiles: () => assert.fail('unexpected upload') });
  eventAt(s.win, 'blur');
  assert.deepEqual(other, []);
  eventAt(s.root, 'dragover', { files: false });
  assert.deepEqual(other, []);
  clean();
  eventAt(s.root, 'dragover');
  assert.deepEqual(other, []);
});

test('changing workbench project scope synchronously dismisses the previous mask', () => {
  const first = setup();
  eventAt(first.root, 'dragover');
  first.unbind();
  const second = setup();
  eventAt(second.root, 'dragover', { files: false });
  assert.deepEqual(first.states, [true, false]);
  assert.deepEqual(second.states, []);
  assert.deepEqual(second.uploads, []);
  second.unbind();
});
