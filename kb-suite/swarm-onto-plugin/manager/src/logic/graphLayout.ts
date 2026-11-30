// Radial layout of the package graph (ontology-package/v1 §5), in a fixed
// 616 x 668 drawing space, the same geometry as the design:
// - two hops: the centre in the middle, related objects around it, entries that
//   reference the centre in a column on the right, second-hop objects faded and
//   pushed outward from the neighbour they hang off;
// - all: objects on an ellipse, the other entries on a small inner circle.

import type { EntryType, Graph, GraphEdge } from '../api/types.ts';

export type Kind = 'center' | 'nb' | 'ref' | 'dim' | 'all' | 'allref';

export type Placed = {
  id: string;
  label: string;
  type: EntryType;
  attrs: number;
  x: number;
  y: number;
  k: Kind;
  angle?: number; // radians, neighbours only
  edgeLabel?: string; // neighbours: the relation name
  out?: boolean; // neighbours: the relation points from the centre to it
  parent?: string; // second hop: the neighbour it hangs off
};

export type Layout = { nodes: Map<string, Placed>; edges: GraphEdge[] };

export const CX = 300;
const CY_TWO = 322;
const CY_ALL = 330;

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

function base(n: Graph['nodes'][number]): Omit<Placed, 'x' | 'y' | 'k'> {
  return { id: n.id, label: n.label, type: n.type, attrs: n.attributes_count ?? 0 };
}

function touches(e: GraphEdge, id: string): boolean {
  return e.source === id || e.target === id;
}

function other(e: GraphEdge, id: string): string {
  return e.source === id ? e.target : e.source;
}

// design angles for up to six neighbours; three or fewer go top, left, bottom
function neighbourAngle(i: number, count: number): number {
  const set = count <= 3 ? [-90, 180, 90] : [-90, -145, 160, 120, 90, -35];
  const deg = i < set.length && (count <= 3 || i < count) ? set[i] : 200 - i * 40;
  return (deg * Math.PI) / 180;
}

export function layoutTwoHop(graph: Graph, center: string): Layout {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const out = new Map<string, Placed>();
  const c = byId.get(center);
  if (!c) return { nodes: out, edges: graph.edges };
  out.set(c.id, { ...base(c), x: CX, y: CY_TWO, k: 'center' });

  const centreIsObject = c.type === 'object';
  // neighbours: related objects (an object centre) or the objects a rule/operation uses
  const nbEdges = graph.edges.filter((e) => touches(e, c.id) && (centreIsObject ? e.kind === 'relation' : e.kind === 'reference'));
  const seen = new Set<string>();
  const nbs: { id: string; label: string; out: boolean }[] = [];
  for (const e of nbEdges) {
    const o = other(e, c.id);
    if (seen.has(o) || !byId.has(o)) continue;
    seen.add(o);
    nbs.push({ id: o, label: e.label ?? (e.kind === 'reference' ? '用到' : ''), out: e.source === c.id });
  }
  nbs.forEach((nb, i) => {
    const a = neighbourAngle(i, nbs.length);
    const n = byId.get(nb.id);
    if (!n) return;
    out.set(nb.id, { ...base(n), x: CX + Math.cos(a) * 205, y: CY_TWO + Math.sin(a) * 215, k: 'nb', angle: a, edgeLabel: nb.label, out: nb.out });
  });

  // entries that reference an object centre: a column on the right
  if (centreIsObject) {
    const refs: string[] = [];
    for (const e of graph.edges) {
      if (e.kind !== 'reference' || !touches(e, c.id)) continue;
      const o = other(e, c.id);
      if (!refs.includes(o) && byId.has(o) && !out.has(o)) refs.push(o);
    }
    refs.forEach((id, i) => {
      const n = byId.get(id);
      if (n) out.set(id, { ...base(n), x: 540, y: CY_TWO + (i - (refs.length - 1) / 2) * 96, k: 'ref' });
    });
  }

  // second hop: faded, placed outward from the neighbour it hangs off
  const dimCount = new Map<string, number>();
  for (const n of graph.nodes) {
    if (out.has(n.id)) continue;
    const parent = nbs.find((nb) => graph.edges.some((e) => e.kind === 'relation' && touches(e, nb.id) && touches(e, n.id)));
    if (!parent) continue;
    const p = out.get(parent.id);
    if (!p || p.angle == null) continue;
    const k = dimCount.get(parent.id) ?? 0;
    dimCount.set(parent.id, k + 1);
    const a = p.angle + k * 0.35;
    out.set(n.id, {
      ...base(n),
      x: clamp(CX + Math.cos(a) * 300 - 40, 70, 520),
      y: clamp(CY_TWO + Math.sin(a) * 300, 40, 630),
      k: 'dim',
      parent: parent.id,
    });
  }
  return { nodes: out, edges: graph.edges };
}

export function layoutAll(graph: Graph): Layout {
  const out = new Map<string, Placed>();
  const objects = graph.nodes.filter((n) => n.type === 'object');
  const refs = graph.nodes.filter((n) => n.type !== 'object');
  objects.forEach((n, i) => {
    const a = (i / objects.length) * Math.PI * 2 - Math.PI / 2;
    out.set(n.id, { ...base(n), x: CX + Math.cos(a) * 245, y: CY_ALL + Math.sin(a) * 262, k: 'all' });
  });
  refs.forEach((n, i) => {
    const a = (i / refs.length) * Math.PI * 2;
    out.set(n.id, { ...base(n), x: CX + Math.cos(a) * 118, y: CY_ALL + Math.sin(a) * 118, k: 'allref' });
  });
  return { nodes: out, edges: graph.edges };
}

export type Point = { x: number; y: number };

// position of every node t seconds into a 0.6 s move from the previous layout
export function interpolate(next: Map<string, Placed>, prev: Map<string, Point> | null, progress: number): Map<string, Placed> {
  if (!prev || progress >= 1) return next;
  const f = 1 - (1 - Math.max(0, Math.min(1, progress))) ** 3;
  const res = new Map<string, Placed>();
  for (const [id, v] of next) {
    const q = prev.get(id);
    res.set(id, q ? { ...v, x: q.x + (v.x - q.x) * f, y: q.y + (v.y - q.y) * f } : v);
  }
  return res;
}

// endpoints of the arrow between the centre card and a neighbour: from the card edge to the pill edge
export function neighbourSegment(c: Point, n: Point, out: boolean): [number, number, number, number] {
  const dx = n.x - c.x;
  const dy = n.y - c.y;
  const len = Math.hypot(dx, dy) || 1;
  const x1 = c.x + (dx / len) * 108;
  const y1 = c.y + (dy / len) * 80;
  const x2 = n.x - (dx / len) * 70;
  const y2 = n.y - (dy / len) * 24;
  return out ? [x1, y1, x2, y2] : [x2, y2, x1, y1];
}
