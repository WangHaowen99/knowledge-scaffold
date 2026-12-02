import { describe, expect, it } from 'vitest';
import { layoutPath, MIN_HEIGHT, nodeWidth, ROW_GAP } from '../cards/path';
import type { ReasoningPath } from '../cards/types';

const LABELS = ['换热站', '一次网', '补水泵', '失水率计算', '失水率', '失水率超限上报', '调度中心'];
const demo: ReasoningPath = {
  nodes: LABELS.map((label, i) => ({ id: `n${i}`, label, type: 'object' })),
  edges: LABELS.slice(1).map((_, i) => ({ from: `n${i}`, to: `n${i + 1}`, label: 'r' })),
  context_nodes: [{ id: 'd1', label: '板式换热器' }, { id: 'd2', label: '补水箱' }, { id: 'd3', label: '定压点' }],
};

describe('reasoning path layout', () => {
  it('snakes the design path the way the design canvas places it (within 5 px)', () => {
    const layout = layoutPath(demo, 590);
    const design = [[62, 56], [206, 56], [356, 56], [506, 56], [506, 166], [340, 166], [160, 166]];
    layout.nodes.forEach((node, i) => {
      expect(Math.abs(node.x - design[i][0])).toBeLessThanOrEqual(5);
      expect(node.y).toBe(design[i][1]);
    });
    expect(layout.height).toBe(236);
    const dims = Object.fromEntries(layout.dims.map((dim) => [dim.label, [Math.round(dim.x), dim.y]]));
    expect(dims).toEqual({ 板式换热器: [63, 166], 补水箱: [280, 112], 定压点: [135, 112] });
  });

  it('turns straight down and keeps every node inside the canvas', () => {
    const long: ReasoningPath = { nodes: Array.from({ length: 12 }, (_, i) => ({ id: `n${i}`, label: `对象${i}` })) };
    const layout = layoutPath(long, 590);
    for (const node of layout.nodes) {
      expect(node.x - node.w / 2).toBeGreaterThanOrEqual(15);
      expect(node.x + node.w / 2).toBeLessThanOrEqual(575);
    }
    for (let i = 1; i < layout.nodes.length; i += 1) {
      const [a, b] = [layout.nodes[i - 1], layout.nodes[i]];
      if (a.row !== b.row) {
        expect(b.x).toBe(a.x);
        expect(b.y - a.y).toBe(ROW_GAP);
      }
    }
    expect(new Set(layout.nodes.map((n) => n.row)).size).toBeGreaterThanOrEqual(3);
  });

  it('draws only edges between drawn nodes and has the two-row minimum height', () => {
    const layout = layoutPath({ nodes: [{ id: 'a', label: '甲' }, { id: 'b', label: '乙' }],
      edges: [{ from: 'a', to: 'b', label: '到' }, { from: 'a', to: 'missing' }, { from: 'b', to: 'b' }] });
    expect(layout.edges).toHaveLength(1);
    expect(layout.edges[0].d.startsWith('M')).toBe(true);
    expect(layout.height).toBe(MIN_HEIGHT);
  });

  it('measures Latin letters at about half a CJK character', () => {
    expect(nodeWidth('ab')).toBeLessThan(nodeWidth('甲乙'));
  });
});
