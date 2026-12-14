import assert from 'node:assert/strict';
import test from 'node:test';
import { autoLayout } from '@packs/diagram/ui/flowchart/layout.js';
import { edgeGeometry, nodeSize } from '@packs/diagram/ui/flowchart/flowchartModel.js';
import { createFlowchartEditorSession, reduceFlowchartEditorSession } from '@packs/diagram/ui/flowchart/flowchartEditorState.js';
import { downloadDrawio } from '../src/lib/drawioDownload.js';

const fixture = () => ({ process: { name: '合成流程' }, nodes: [
  { id: 'a', type: 'decision', label: '合成判断', x: 150, y: 60 },
  { id: 'b', type: 'step', label: '合成处理步骤', x: 150, y: 190 },
  { id: 'c', type: 'end', label: '合成结束', x: 150, y: 320 },
], edges: [{ id: 'skip', type: 'cond', from: 'a', to: 'c', label: '合成跳过分支' },
  { id: 'ab', type: 'cond', from: 'a', to: 'b', label: '合成处理' }, { id: 'bc', type: 'seq', from: 'b', to: 'c' }] });

test('cross-layer edges and labels avoid intermediate nodes after layout and reopen', () => {
  const model = fixture();
  const original = edgeGeometry(model.nodes, model.edges).get('skip');
  assert.ok(original.points.length > 2);
  const middle = model.nodes[1]; const { w, h } = nodeSize(middle);
  assert.ok(Math.abs(original.mx - middle.x) > w / 2 || Math.abs(original.my - middle.y) > h / 2 + 10);
  let session = createFlowchartEditorSession(model);
  session = reduceFlowchartEditorSession(session, { type: 'set-positions', positions: autoLayout(model) });
  const laidOut = edgeGeometry(session.model.nodes, session.model.edges).get('skip');
  assert.ok(laidOut.path);
  const reopened = createFlowchartEditorSession(JSON.parse(JSON.stringify(session.model)));
  assert.deepEqual(edgeGeometry(reopened.model.nodes, reopened.model.edges).get('skip'), laidOut);
  session = reduceFlowchartEditorSession(session, { type: 'undo' });
  assert.deepEqual(edgeGeometry(session.model.nodes, session.model.edges).get('skip'), original);
});

test('parallel edges survive automatic layout without losing identity', () => {
  const model = fixture();
  model.edges.push({ id: 'parallel', type: 'cond', from: 'a', to: 'c', label: '合成并行' });
  const positions = autoLayout(model);
  const nodes = model.nodes.map((node) => ({ ...node, ...positions[node.id] }));
  const geometry = edgeGeometry(nodes, model.edges);
  assert.equal(geometry.size, 4);
  assert.notDeepEqual(geometry.get('skip'), geometry.get('parallel'));
});

test('drawio download uses current XML without saving the artifact', async () => {
  const xml = '<mxfile><diagram name="synthetic" /></mxfile>';
  const originalDocument = globalThis.document;
  let clicked = false;
  globalThis.document = { body: { appendChild() {} }, createElement: () => ({ click() { clicked = true; }, remove() {} }) };
  try {
    await downloadDrawio({ artifactDrawio() { throw new Error('stale source must not be read'); } }, 'project_alpha', 'diagram.flowchart', 'flow_demo', { xml });
    assert.ok(clicked);
  } finally { globalThis.document = originalDocument; }
});
