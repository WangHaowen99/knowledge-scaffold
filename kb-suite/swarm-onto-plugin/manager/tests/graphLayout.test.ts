import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { Graph } from '../src/api/types.ts';
import { interpolate, layoutAll, layoutTwoHop, neighbourSegment } from '../src/logic/graphLayout.ts';

const o = (key: string, hop?: 0 | 1 | 2) => ({ id: `object:${key}`, type: 'object' as const, key, label: key, attributes_count: 2, hop });
const graph: Graph = {
  nodes: [o('泵', 0), o('网', 1), o('箱', 1), o('站', 1), o('软水', 2), { id: 'rule:启停', type: 'rule', key: '启停', label: '启停', hop: 1 }],
  edges: [
    { source: 'object:泵', target: 'object:网', kind: 'relation', label: '补水' },
    { source: 'object:箱', target: 'object:泵', kind: 'relation', label: '供水' },
    { source: 'object:泵', target: 'object:站', kind: 'relation', label: '归属' },
    { source: 'object:软水', target: 'object:箱', kind: 'relation', label: '补给' },
    { source: 'rule:启停', target: 'object:泵', kind: 'reference', label: '用到' },
  ],
};

test('three neighbours go top, left and bottom; relation direction follows the edge', () => {
  const l = layoutTwoHop(graph, 'object:泵').nodes;
  assert.deepEqual([l.get('object:泵')?.x, l.get('object:泵')?.y], [300, 322]);
  const net = l.get('object:网');
  assert.equal(net?.k, 'nb');
  assert.equal(Math.round(net?.x ?? 0), 300);
  assert.equal(Math.round(net?.y ?? 0), 107);
  assert.equal(net?.out, true);
  assert.equal(Math.round(l.get('object:箱')?.x ?? 0), 95);
  assert.equal(l.get('object:箱')?.out, false);
  assert.equal(l.get('object:箱')?.edgeLabel, '供水');
  assert.equal(Math.round(l.get('object:站')?.y ?? 0), 537);
});

test('entries that reference the centre form a right-hand column; second hop hangs off its neighbour', () => {
  const l = layoutTwoHop(graph, 'object:泵').nodes;
  assert.deepEqual([l.get('rule:启停')?.k, l.get('rule:启停')?.x, l.get('rule:启停')?.y], ['ref', 540, 322]);
  const dim = l.get('object:软水');
  assert.equal(dim?.k, 'dim');
  assert.equal(dim?.parent, 'object:箱');
  assert.equal(dim?.x, 70); // pushed outward to the left and clamped
});

test('a rule at the centre shows the objects it uses as neighbours', () => {
  const l = layoutTwoHop(graph, 'rule:启停').nodes;
  assert.equal(l.get('object:泵')?.k, 'nb');
  assert.equal(l.get('object:泵')?.edgeLabel, '用到');
});

test('the whole graph: objects on the ellipse, other entries on the inner circle', () => {
  const l = layoutAll(graph).nodes;
  assert.equal(l.get('object:泵')?.k, 'all');
  assert.equal(Math.round(l.get('object:泵')?.y ?? 0), 68); // first object at the top
  assert.equal(l.get('rule:启停')?.k, 'allref');
  assert.equal(Math.round(l.get('rule:启停')?.x ?? 0), 418);
});

test('moves ease out over the transition and new nodes start at their place', () => {
  const next = layoutTwoHop(graph, 'object:泵').nodes;
  const prev = new Map([['object:泵', { x: 100, y: 100 }]]);
  const half = interpolate(next, prev, 0.5).get('object:泵');
  assert.ok(half && half.x > 200 && half.x < 300);
  assert.equal(interpolate(next, prev, 1).get('object:泵')?.x, 300);
  assert.equal(interpolate(next, prev, 0.5).get('object:网')?.x, next.get('object:网')?.x);
});

test('arrows start at the card edge and point the relation way', () => {
  const c = { x: 300, y: 322 };
  const n = { x: 300, y: 107 };
  assert.deepEqual(neighbourSegment(c, n, true).map(Math.round), [300, 242, 300, 131]);
  assert.deepEqual(neighbourSegment(c, n, false).map(Math.round), [300, 131, 300, 242]);
});
