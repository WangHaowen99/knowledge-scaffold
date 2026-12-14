// Paths are derived from node positions, so moving, undoing and reopening never reuses stale bends.
const intersects = (a, b, box) => {
  let low = 0; let high = 1;
  for (const [start, delta, min, max] of [[a.x, b.x - a.x, box.left, box.right], [a.y, b.y - a.y, box.top, box.bottom]]) {
    if (!delta) { if (start <= min || start >= max) return false; }
    else {
      const t1 = (min - start) / delta; const t2 = (max - start) / delta;
      low = Math.max(low, Math.min(t1, t2)); high = Math.min(high, Math.max(t1, t2));
      if (low >= high) return false;
    }
  }
  return high > 0 && low < 1;
};
const distance = (a, b) => Math.hypot(b.x - a.x, b.y - a.y);
const clear = (points, boxes) => points.slice(1).every((p, i) => !boxes.some((box) => intersects(points[i], p, box)));

export function routeEdge(start, end, boxes, labelWidth = 0) {
  let points = [start, end];
  if (!clear(points, boxes)) {
    // A visibility grid uses the free corridors just outside each obstacle.
    const xs = [...new Set([start.x, end.x, ...boxes.flatMap((b) => [b.left - 12, b.right + 12])])].sort((a, b) => a - b);
    const ys = [...new Set([start.y, end.y, ...boxes.flatMap((b) => [b.top - 12, b.bottom + 12])])].sort((a, b) => a - b);
    const key = (x, y) => `${x}:${y}`;
    const pending = [{ x: start.x, y: start.y, cost: 0 }];
    const costs = new Map([[key(start.x, start.y), 0]]); const previous = new Map();
    while (pending.length) {
      pending.sort((a, b) => b.cost - a.cost);
      const current = pending.pop(); const id = key(current.x, current.y);
      if (current.cost !== costs.get(id)) continue;
      if (current.x === end.x && current.y === end.y) {
        points = [end]; let cursor = id;
        while (previous.has(cursor)) { const p = previous.get(cursor); points.unshift(p); cursor = key(p.x, p.y); }
        break;
      }
      const xi = xs.indexOf(current.x); const yi = ys.indexOf(current.y);
      const neighbors = [[xs[xi - 1], current.y], [xs[xi + 1], current.y], [current.x, ys[yi - 1]], [current.x, ys[yi + 1]]];
      for (const [x, y] of neighbors) {
        if (x === undefined || y === undefined) continue;
        const next = { x, y }; const nid = key(x, y);
        if (!clear([current, next], boxes)) continue;
        const cost = current.cost + distance(current, next) + 1;
        if (cost >= (costs.get(nid) ?? Infinity)) continue;
        costs.set(nid, cost); previous.set(nid, { x: current.x, y: current.y }); pending.push({ ...next, cost });
      }
    }
  }
  const middle = { x: (start.x + end.x) / 2, y: (start.y + end.y) / 2 };
  let label = middle;
  const candidates = points.slice(1).map((p, i) => ({
    x: (p.x + points[i].x) / 2, y: (p.y + points[i].y) / 2, length: distance(p, points[i]),
  })).sort((a, b) => b.length - a.length);
  if (points.length === 2) candidates.unshift({ ...middle, length: distance(start, end) });
  const padded = boxes.map((b) => ({ left: b.left - labelWidth / 2, right: b.right + labelWidth / 2, top: b.top - 14, bottom: b.bottom + 14 }));
  const free = (p) => !padded.some((b) => p.x > b.left && p.x < b.right && p.y > b.top && p.y < b.bottom);
  label = candidates.find(free) || middle;
  if (!free(label)) {
    const right = Math.max(start.x, end.x, ...boxes.map((b) => b.right)) + labelWidth / 2 + 20;
    label = { x: right, y: middle.y };
  }
  return { points, mx: label.x, my: label.y, path: points.map((p, i) => `${i ? 'L' : 'M'}${p.x} ${p.y}`).join(' ') };
}
