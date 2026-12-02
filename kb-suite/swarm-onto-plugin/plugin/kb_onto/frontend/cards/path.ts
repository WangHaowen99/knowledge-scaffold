// Layout of the reasoning-path card: the visited nodes snake left to right, then right to left a row lower,
// each turn straight down; the context nodes (dim) take the free room. Same geometry as the design canvas
// (590 wide, rows 110 apart, 52 between nodes, 15 margin).
import type { NodeType, ReasoningPath } from './types';

export const ROW_Y0 = 56;
export const ROW_GAP = 110;
export const NODE_GAP = 52;
export const MARGIN = 15;
export const CANVAS_TAIL = 70;
/** context nodes between two rows sit this far below the upper row */
const MID_BAND = 56;
/** two rows, as in the design, so the card does not grow while the path is drawn */
export const MIN_HEIGHT = 236;

const NODE_CHAR = 12.5;
const NODE_CHROME = 56;
const DIM_CHAR = 11.5;
const DIM_CHROME = 30;

export interface PlacedNode {
  id: string;
  no: number;
  label: string;
  type: NodeType;
  value?: string;
  x: number;
  y: number;
  w: number;
  row: number;
}

export interface PlacedEdge {
  from: number;
  to: number;
  label: string;
  /** path data */
  d: string;
  length: number;
  labelX: number;
  labelY: number;
}

export interface PlacedDim {
  id: string;
  label: string;
  type: NodeType;
  x: number;
  y: number;
}

export interface PathLayout {
  width: number;
  height: number;
  nodes: PlacedNode[];
  edges: PlacedEdge[];
  dims: PlacedDim[];
}

/** Width of a label in CJK-sized characters (Latin letters and digits count about half). */
export function textUnits(text: string): number {
  let units = 0;
  for (const ch of text) units += /[\x20-\x7e]/.test(ch) ? 0.55 : 1;
  return units;
}

export const nodeWidth = (label: string): number => NODE_CHROME + NODE_CHAR * textUnits(label);
export const dimWidth = (label: string): number => DIM_CHROME + DIM_CHAR * textUnits(label);

function placeNodes(path: ReasoningPath, width: number): PlacedNode[] {
  const placed: PlacedNode[] = [];
  let row = 0;
  let cursor = MARGIN; // left edge of the next node (rows to the right) or right edge (rows to the left)
  (path.nodes || []).forEach((node, index) => {
    const w = nodeWidth(node.label);
    const rightward = row % 2 === 0;
    const fits = rightward ? cursor + w <= width - MARGIN : cursor - w >= MARGIN;
    if (index > 0 && !fits) {
      const last = placed[placed.length - 1];
      row += 1;
      // the first node of the next row sits under the last one, so the turn is a straight drop
      cursor = row % 2 === 0 ? last.x - w / 2 : last.x + w / 2;
    }
    const goingRight = row % 2 === 0;
    const x = goingRight ? cursor + w / 2 : cursor - w / 2;
    placed.push({
      id: node.id, no: node.no ?? index + 1, label: node.label, type: node.type || 'object', value: node.value,
      x, y: ROW_Y0 + row * ROW_GAP, w, row,
    });
    cursor = goingRight ? x + w / 2 + NODE_GAP : x - w / 2 - NODE_GAP;
  });
  return placed;
}

function edgeBetween(a: PlacedNode, b: PlacedNode, label: string, from: number, to: number): PlacedEdge {
  if (a.row === b.row) {
    const rightward = b.x > a.x;
    const x1 = rightward ? a.x + a.w / 2 - 0.75 : a.x - a.w / 2 + 0.75;
    const x2 = rightward ? b.x - b.w / 2 - 3 : b.x + b.w / 2 + 3;
    return {
      from, to, label, d: `M${x1.toFixed(1)} ${a.y} L${x2.toFixed(1)} ${b.y}`, length: Math.abs(x2 - x1),
      labelX: (a.x + b.x) / 2, labelY: b.y - 14,
    };
  }
  if (Math.abs(a.x - b.x) < 1) {
    // the turn of the snake: a straight drop to the right of the value line under the node
    const x = a.x + 34;
    return {
      from, to, label, d: `M${x.toFixed(1)} ${a.y + 16} L${x.toFixed(1)} ${b.y - 16}`, length: b.y - a.y - 32,
      labelX: a.x + 62, labelY: (a.y + b.y) / 2,
    };
  }
  const y1 = a.y + (b.y > a.y ? 16 : -16);
  const y2 = b.y + (b.y > a.y ? -16 : 16);
  const length = Math.hypot(b.x - a.x, y2 - y1);
  return {
    from, to, label, d: `M${a.x.toFixed(1)} ${y1} L${b.x.toFixed(1)} ${y2}`, length,
    labelX: (a.x + b.x) / 2, labelY: (y1 + y2) / 2,
  };
}

function placeEdges(path: ReasoningPath, nodes: PlacedNode[]): PlacedEdge[] {
  const index = new Map(nodes.map((node, i) => [node.id, i]));
  const edges: PlacedEdge[] = [];
  for (const edge of path.edges || []) {
    const from = index.get(edge.from);
    const to = index.get(edge.to);
    if (from == null || to == null || from === to) continue;
    // an edge is drawn when its later end appears; keep it pointing the way the data says
    edges.push(edgeBetween(nodes[from], nodes[to], edge.label || '', from, to));
  }
  return edges;
}

/** Free spots for the context nodes: the empty end of the last row, then the bands between rows. */
function dimSlots(nodes: PlacedNode[], width: number): Array<{ x: number; y: number; room: number }> {
  const slots: Array<{ x: number; y: number; room: number }> = [];
  if (nodes.length === 0) return slots;
  const last = nodes[nodes.length - 1];
  const lastRow = nodes.filter((node) => node.row === last.row);
  if (last.row % 2 === 1) {
    const left = Math.min(...lastRow.map((node) => node.x - node.w / 2));
    slots.push({ x: (MARGIN + left) / 2, y: last.y, room: left - MARGIN });
  } else {
    const right = Math.max(...lastRow.map((node) => node.x + node.w / 2));
    slots.push({ x: (right + width - MARGIN) / 2, y: last.y, room: width - MARGIN - right });
  }
  for (let row = 0; row < last.row; row += 1) {
    const upper = nodes.filter((node) => node.row === row).sort((a, b) => a.x - b.x);
    const mids: Array<{ x: number; y: number; room: number }> = [];
    for (let i = 0; i + 1 < upper.length; i += 1) {
      mids.push({ x: (upper[i].x + upper[i + 1].x) / 2, y: upper[i].y + MID_BAND, room: upper[i + 1].x - upper[i].x });
    }
    // the gap nearest the centre first, then the others from the left (the right end has the turn)
    const centre = mids.reduce((best, slot) => (Math.abs(slot.x - width / 2) < Math.abs(best.x - width / 2) ? slot : best),
      mids[0]);
    if (centre) slots.push(centre, ...mids.filter((slot) => slot !== centre));
  }
  return slots;
}

export function layoutPath(path: ReasoningPath, width = 590): PathLayout {
  const nodes = placeNodes(path, width);
  const edges = placeEdges(path, nodes);
  const free = dimSlots(nodes, width);
  const lowest = nodes.length ? Math.max(...nodes.map((node) => node.y)) : ROW_Y0;
  const dims: PlacedDim[] = [];
  let extraY = lowest + 50;
  let extraX = MARGIN;
  for (const node of path.context_nodes || []) {
    const w = dimWidth(node.label);
    const slotIndex = free.findIndex((slot) => slot.room >= w + 4);
    if (slotIndex >= 0) {
      const [slot] = free.splice(slotIndex, 1);
      dims.push({ id: node.id, label: node.label, type: node.type || 'object', x: slot.x, y: slot.y });
      continue;
    }
    // no free room left: a line of their own under the path
    if (extraX + w > width - MARGIN) {
      extraY += 34;
      extraX = MARGIN;
    }
    dims.push({ id: node.id, label: node.label, type: node.type || 'object', x: extraX + w / 2, y: extraY });
    extraX += w + 12;
  }
  const dimBottom = dims.length ? Math.max(...dims.map((dim) => dim.y)) + 40 : 0;
  return { width, height: Math.max(lowest + CANVAS_TAIL, dimBottom, MIN_HEIGHT), nodes, edges, dims };
}
