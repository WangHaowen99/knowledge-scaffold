import { ArrowUpRight, Crosshair, Maximize, PinOff, Search, Shuffle, X, ZoomIn, ZoomOut } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from 'react';
import { formatTime } from './format';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { WikiGraph, WikiPage, WikiPageItem, WikiPageType } from './types';
import { Empty, Spinner } from './ui';
import { findNode, folderLabel, mostLinked, pageMeta, pickSearchHit, resizedView, type GraphView as View } from './wikiView';

const TYPE_LABEL: Record<WikiPageType, string> = { index: '索引', summary: '文档', entity: '实体', concept: '概念' };
const NODE_COLOR: Record<WikiPageType, string> = {
  index: 'var(--color-text-secondary)',
  summary: 'var(--color-feedback-warning)',
  entity: 'var(--color-action-primary)',
  concept: 'var(--color-feedback-success)',
};
const LINK_RE = /\[\[([^[\]|\n]+?)(?:\|([^[\]\n]+?))?\]\]/g;
const plain = (text: string) => text.replace(LINK_RE, (_, slug: string, label?: string) => label ?? slug);

// labels are capsules: their width follows the text, measured once per label and size
let measurer: CanvasRenderingContext2D | null = null;
const widths = new Map<string, number>();
function labelWidth(text: string, big = false): number {
  const key = big ? `b:${text}` : text;
  const known = widths.get(key);
  if (known !== undefined) return known;
  measurer ??= document.createElement('canvas').getContext('2d');
  const fallback = text.length * (big ? 14 : 12);
  if (measurer) measurer.font = `${big ? '600 14px' : '12px'} ${getComputedStyle(document.body).fontFamily}`;
  const width = measurer ? measurer.measureText(text).width : fallback;
  widths.set(key, width);
  return width;
}
const shortTitle = (title: string) => (title.length > 18 ? `${title.slice(0, 18)}…` : title);
// labels and their halo keep a constant on-screen size, down to this zoom
const labelScale = (k: number) => 1 / Math.max(k, 0.6);
const pillWidth = (text: string, big: boolean) => labelWidth(text, big) + (big ? 14 : 12) * 2 + 8;
const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

// Force parameters, in world units (one unit is one screen pixel at zoom 1).
const CHARGE = 220;
const LINK_DISTANCE = 70;
// divided by the quieter end's link count and split so the busier end moves less (as d3-force does); a hub
// taking the full pull of every link overshoots further each frame and is flung far off
const LINK_STRENGTH = 0.8;
const GRAVITY = 0.02; // pulls every component toward the origin so islands stay in view
const COLLIDE_GAP = 16;
const DAMPING = 0.6;
const ALPHA_MIN = 0.005;
const MIN_ZOOM = 0.2;
const MAX_ZOOM = 4;
const CLICK_SLOP_PX = 4; // a press that moves less than this is a click, not a drag
const FIT_MAX_ZOOM = 1.2;
const LABEL_ZOOM = 1.25; // above this zoom every label shows
const LABEL_SHARE = 0.35; // below it, only the best-linked share of nodes is labelled
const OVERVIEW_LIMIT = 150;
const AROUND_LIMIT = 300;
const LOOKUP_DELAY_MS = 350;

/** a search the loaded nodes could not answer, asked of every page */
type Lookup = { q: string; state: 'searching' | 'none' | 'outside'; slug?: string; title?: string };

type SimNode = {
  slug: string;
  title: string;
  type: WikiPageType;
  degree: number;
  r: number;
  x: number;
  y: number;
  vx: number;
  vy: number;
  pinned: boolean;
};
/** `bias`: the share of the pull the target takes */
type SimEdge = { source: SimNode; target: SimNode; strength: number; bias: number };

function buildSim(graph: WikiGraph) {
  const nodes: SimNode[] = graph.nodes.map((n, i) => {
    // sunflower seeding gives an even, deterministic start without overlaps
    const angle = i * 2.39996;
    const radius = 18 * Math.sqrt(i + 1);
    return {
      slug: n.slug,
      title: n.title,
      type: n.page_type,
      degree: n.degree,
      r: 5 + Math.min(9, Math.sqrt(n.degree) * 2),
      x: Math.cos(angle) * radius,
      y: Math.sin(angle) * radius,
      vx: 0,
      vy: 0,
      pinned: false,
    };
  });
  const bySlug = new Map(nodes.map((n) => [n.slug, n]));
  const edges: SimEdge[] = [];
  for (const e of graph.edges) {
    const source = bySlug.get(e.source);
    const target = bySlug.get(e.target);
    if (source && target && source !== target) edges.push({ source, target, strength: 0, bias: 0.5 });
  }
  const links = new Map<SimNode, number>();
  for (const e of edges) {
    links.set(e.source, (links.get(e.source) ?? 0) + 1);
    links.set(e.target, (links.get(e.target) ?? 0) + 1);
  }
  for (const e of edges) {
    const s = links.get(e.source)!;
    const t = links.get(e.target)!;
    e.strength = LINK_STRENGTH / Math.min(s, t);
    e.bias = s / (s + t);
  }
  const neighbors = new Map(nodes.map((n) => [n.slug, new Set<string>()]));
  for (const e of edges) {
    neighbors.get(e.source.slug)!.add(e.target.slug);
    neighbors.get(e.target.slug)!.add(e.source.slug);
  }
  const ranked = [...nodes].sort((a, b) => b.degree - a.degree);
  const labelDegree = ranked[Math.min(ranked.length - 1, Math.floor(ranked.length * LABEL_SHARE))]?.degree ?? 0;
  return { nodes, edges, bySlug, neighbors, labelDegree };
}

function step(nodes: SimNode[], edges: SimEdge[], alpha: number) {
  for (let i = 0; i < nodes.length; i += 1) {
    const a = nodes[i];
    for (let j = i + 1; j < nodes.length; j += 1) {
      const b = nodes[j];
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const d2 = dx * dx + dy * dy || 0.01;
      const push = (CHARGE * alpha) / d2;
      a.vx += dx * push;
      a.vy += dy * push;
      b.vx -= dx * push;
      b.vy -= dy * push;
      const d = Math.sqrt(d2);
      const min = a.r + b.r + COLLIDE_GAP;
      if (d < min) {
        const share = ((min - d) / d) * 0.5;
        a.x += dx * share;
        a.y += dy * share;
        b.x -= dx * share;
        b.y -= dy * share;
      }
    }
  }
  for (const { source, target, strength, bias } of edges) {
    const dx = target.x - source.x;
    const dy = target.y - source.y;
    const d = Math.sqrt(dx * dx + dy * dy) || 1;
    const pull = ((d - LINK_DISTANCE) / d) * strength * alpha;
    source.vx += dx * pull * (1 - bias);
    source.vy += dy * pull * (1 - bias);
    target.vx -= dx * pull * bias;
    target.vy -= dy * pull * bias;
  }
  for (const n of nodes) {
    if (n.pinned) {
      n.vx = 0;
      n.vy = 0;
      continue;
    }
    n.vx = (n.vx - n.x * GRAVITY * alpha) * DAMPING;
    n.vy = (n.vy - n.y * GRAVITY * alpha) * DAMPING;
    n.x += n.vx;
    n.y += n.vy;
  }
}

// A gentle arc between the two centres; the nodes are drawn over its ends.
function edgePath({ source, target }: SimEdge): string {
  const cx = (source.x + target.x) / 2 - (target.y - source.y) * 0.12;
  const cy = (source.y + target.y) / 2 + (target.x - source.x) * 0.12;
  return `M${source.x},${source.y} Q${cx},${cy} ${target.x},${target.y}`;
}

function NodeCard({
  kbId,
  node,
  onClose,
  onOpen,
  onPick,
  onFocus,
  onDoc,
}: {
  kbId: string;
  node: SimNode;
  onClose: () => void;
  onOpen: () => void;
  onPick: (slug: string) => void;
  onFocus: () => void;
  onDoc?: (docId: string) => void;
}) {
  const [page, setPage] = useState<WikiPage | null | undefined>(undefined);
  const box = useRef<HTMLElement>(null);
  useEffect(() => {
    let live = true;
    setPage(undefined);
    if (box.current) box.current.scrollTop = 0;
    rpc
      .call<WikiPage>('wiki.page', { kb_id: kbId, slug: node.slug })
      .then((p) => live && setPage(p))
      .catch(() => live && setPage(null));
    return () => {
      live = false;
    };
  }, [kbId, node.slug]);
  const summary = page === undefined ? null : plain(page?.summary || '');
  const meta = page ? pageMeta(page, formatTime) : [];
  const refs = (label: string, items: { slug: string; title: string }[]) =>
    items.length ? (
      <>
        <div className="graph-card-meta">
          {label}（{items.length}）
        </div>
        <div className="graph-card-neighbors">
          {items.slice(0, 12).map((r) => (
            <button key={r.slug} onClick={() => onPick(r.slug)}>
              {r.title}
            </button>
          ))}
        </div>
      </>
    ) : null;
  return (
    <aside ref={box} className="graph-card" aria-label="节点详情">
      <div className="graph-card-head">
        <div className="graph-card-title">{node.title}</div>
        <span className="graph-card-type" style={{ color: NODE_COLOR[node.type] }}>
          {TYPE_LABEL[node.type]}
        </span>
        <div className="graph-card-tools">
          <button className="icon-btn" onClick={onFocus} title="聚焦邻居" aria-label="聚焦邻居">
            <Crosshair size={15} />
          </button>
          <button className="icon-btn" onClick={onOpen} title="打开页面" aria-label="打开页面">
            <ArrowUpRight size={15} />
          </button>
          <button className="icon-btn" onClick={onClose} title="关闭" aria-label="关闭">
            <X size={15} />
          </button>
        </div>
      </div>
      {meta.length ? <div className="graph-card-sub">{meta.join(' · ')}</div> : null}
      <div className="graph-card-summary">{summary === null ? <Spinner size={12} /> : summary || '暂无摘要'}</div>
      {page ? refs('链接到', page.links_to) : null}
      {page ? refs('被链接自', page.linked_from) : null}
      {page?.sources.length ? (
        <>
          <div className="graph-card-meta">来源文档（{page.sources.length}）</div>
          <div className="graph-card-sources">
            {page.sources.slice(0, 8).map((d) => {
              const folder = folderLabel(d.folder_path);
              return (
                <button key={d.id} disabled={!onDoc} onClick={() => onDoc?.(d.id)} title={onDoc ? '在目录中打开' : undefined}>
                  <span>{d.title}</span>
                  {folder ? <span className="wiki-source-path">{folder}</span> : null}
                </button>
              );
            })}
          </div>
        </>
      ) : null}
    </aside>
  );
}

export default function WikiGraphView({
  kbId,
  hidden,
  onHiddenChange,
  onOpen,
  onDoc,
}: {
  kbId: string;
  hidden: ReadonlySet<WikiPageType>;
  onHiddenChange: (next: Set<WikiPageType>) => void;
  onOpen: (slug: string) => void;
  onDoc?: (docId: string) => void;
}) {
  const notify = useToast();
  const [graph, setGraph] = useState<WikiGraph | null>(null);
  const [hover, setHover] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [lookup, setLookup] = useState<Lookup | null>(null);
  const [, setPinTick] = useState(0);
  const overview = useRef<WikiGraph | null>(null);
  // the page a search loaded the graph around; null while the overview is shown
  const around = useRef<string | null>(null);

  useEffect(() => {
    setGraph(null);
    setSelected(null);
    around.current = null;
    rpc
      .call<WikiGraph>('wiki.graph', { kb_id: kbId, limit: OVERVIEW_LIMIT })
      .then((g) => {
        overview.current = g;
        setGraph(g);
      })
      .catch((err) => notify(errorText(err), true));
  }, [kbId, notify]);

  const sim = useMemo(() => (graph ? buildSim(graph) : null), [graph]);
  const simRef = useRef(sim);
  simRef.current = sim;
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const svgRef = useRef<SVGSVGElement>(null);
  const viewportRef = useRef<SVGGElement>(null);
  const nodeEls = useRef(new Map<string, SVGGElement>());
  const labelEls = useRef(new Map<string, SVGGElement>());
  const edgeEls = useRef<(SVGPathElement | null)[]>([]);
  const view = useRef<View>({ x: 0, y: 0, k: 1 });
  const alpha = useRef(1);
  const alphaTarget = useRef(0);
  const fitted = useRef(false);
  const tween = useRef(0);
  // where the running tween ends, so a resize can retarget it
  const tweenTarget = useRef<View | null>(null);
  const hiddenRef = useRef(hidden);
  hiddenRef.current = hidden;
  // the page a search loaded the next graph around, selected instead of the most-linked node
  const searchCentre = useRef<string | null>(null);
  // centre the selection once the layout settles
  const pendingCentre = useRef(false);

  const visibleNodes = useCallback(
    () => (sim ? sim.nodes.filter((n) => !hiddenRef.current.has(n.type)) : []),
    [sim],
  );

  const applyView = useCallback(() => {
    const { x, y, k } = view.current;
    const vp = viewportRef.current;
    if (!vp) return;
    vp.setAttribute('transform', `translate(${x},${y}) scale(${k})`);
    const scale = labelScale(k);
    vp.style.setProperty('--label-scale', String(scale));
    vp.querySelectorAll('.wiki-pill').forEach((el) => el.setAttribute('transform', `scale(${scale})`));
    svgRef.current?.classList.toggle('graph-zoomed', k > LABEL_ZOOM);
  }, []);

  const stopTween = useCallback(() => {
    cancelAnimationFrame(tween.current);
    tweenTarget.current = null;
  }, []);

  const animateTo = useCallback(
    (target: View) => {
      stopTween();
      if (reducedMotion()) {
        view.current = target;
        applyView();
        return;
      }
      const from = { ...view.current };
      const start = performance.now();
      tweenTarget.current = target;
      const frame = (now: number) => {
        const p = Math.min(1, (now - start) / 380);
        const e = 1 - (1 - p) ** 3;
        view.current = { x: from.x + (target.x - from.x) * e, y: from.y + (target.y - from.y) * e, k: from.k + (target.k - from.k) * e };
        applyView();
        if (p < 1) tween.current = requestAnimationFrame(frame);
        else tweenTarget.current = null;
      };
      tween.current = requestAnimationFrame(frame);
    },
    [applyView, stopTween],
  );

  const fit = useCallback(
    (subset?: SimNode[], smooth = true) => {
      const svg = svgRef.current;
      const list = subset ?? visibleNodes();
      if (!svg || !list.length) return;
      const box = svg.getBoundingClientRect();
      if (!box.width || !box.height) return;
      const xs = list.map((n) => n.x);
      const ys = list.map((n) => n.y);
      // extra room on the right for labels
      const x0 = Math.min(...xs) - 40;
      const x1 = Math.max(...xs) + 140;
      const y0 = Math.min(...ys) - 40;
      const y1 = Math.max(...ys) + 40;
      const k = Math.min(FIT_MAX_ZOOM, Math.min(box.width / (x1 - x0), box.height / (y1 - y0)) * 0.92);
      const target = { k, x: box.width / 2 - ((x0 + x1) / 2) * k, y: box.height / 2 - ((y0 + y1) / 2) * k };
      if (smooth) animateTo(target);
      else {
        stopTween();
        view.current = target;
        applyView();
      }
    },
    [visibleNodes, animateTo, applyView, stopTween],
  );

  const reheat = useCallback((to = 0.5) => {
    alpha.current = Math.max(alpha.current, to);
  }, []);

  const centreOn = useCallback(
    (node: SimNode) => {
      const svg = svgRef.current;
      if (!svg) return;
      const box = svg.getBoundingClientRect();
      const k = Math.max(view.current.k, 1.4);
      animateTo({ k, x: box.width / 2 - node.x * k, y: box.height / 2 - node.y * k });
    },
    [animateTo],
  );

  useEffect(() => {
    if (!sim) return;
    const slug = searchCentre.current;
    searchCentre.current = null;
    const hit = slug ? sim.bySlug.get(slug) : undefined;
    const node = hit ?? mostLinked(sim.nodes, sim.edges, hiddenRef.current);
    if (hit && hiddenRef.current.has(hit.type)) onHiddenChange(new Set([...hiddenRef.current].filter((t) => t !== hit.type)));
    setSelected(node?.slug ?? null);
    pendingCentre.current = !!node;
  }, [sim, onHiddenChange]);

  // simulation loop: positions are written straight to the DOM, React only owns classes
  useEffect(() => {
    if (!sim) return;
    alpha.current = 1;
    fitted.current = false;
    let raf = 0;
    const frame = () => {
      if (alpha.current > ALPHA_MIN || alphaTarget.current) {
        const live = sim.nodes.filter((n) => !hiddenRef.current.has(n.type));
        const liveEdges = sim.edges.filter((e) => !hiddenRef.current.has(e.source.type) && !hiddenRef.current.has(e.target.type));
        step(live, liveEdges, alpha.current);
        alpha.current += (alphaTarget.current - alpha.current) * 0.02;
        if (!fitted.current && alpha.current < 0.08) {
          fitted.current = true;
          fit(undefined, false);
          const centre = pendingCentre.current && selectedRef.current ? sim.bySlug.get(selectedRef.current) : undefined;
          pendingCentre.current = false;
          if (centre) centreOn(centre);
        }
        for (const n of live) {
          const at = `translate(${n.x},${n.y})`;
          nodeEls.current.get(n.slug)?.setAttribute('transform', at);
          labelEls.current.get(n.slug)?.setAttribute('transform', at);
        }
        sim.edges.forEach((e, i) => edgeEls.current[i]?.setAttribute('d', edgePath(e)));
      }
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [sim, fit, centreOn]);

  useEffect(() => reheat(0.3), [hidden, reheat]);

  // wheel zoom needs a non-passive listener to stop the page from scrolling
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      stopTween();
      zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX, e.clientY);
    };
    svg.addEventListener('wheel', onWheel, { passive: false });
    return () => svg.removeEventListener('wheel', onWheel);
  });

  // the canvas resizes when the node column opens or closes: keep its middle there and the selection in view
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    let size = { width: 0, height: 0 };
    const observer = new ResizeObserver(([entry]) => {
      const before = size;
      size = { width: entry.contentRect.width, height: entry.contentRect.height };
      if (!before.width || !before.height || !size.width || !size.height) return;
      if (size.width === before.width && size.height === before.height) return;
      const base = tweenTarget.current ?? view.current;
      const node = selectedRef.current ? simRef.current?.bySlug.get(selectedRef.current) : undefined;
      const onScreen = base.k * labelScale(base.k);
      const keep = node && {
        x: node.x,
        y: node.y,
        // the selected capsule is 32px high with a 5px ring
        marginX: (pillWidth(shortTitle(node.title), true) / 2 + 5) * onScreen + 16,
        marginY: 21 * onScreen + 16,
      };
      animateTo(resizedView(base, before, size, keep));
    });
    observer.observe(svg);
    return () => observer.disconnect();
  }, [sim, animateTo]);

  const toWorld = (clientX: number, clientY: number) => {
    const box = svgRef.current!.getBoundingClientRect();
    const { x, y, k } = view.current;
    return { x: (clientX - box.left - x) / k, y: (clientY - box.top - y) / k };
  };

  function zoomAt(factor: number, clientX?: number, clientY?: number) {
    const box = svgRef.current!.getBoundingClientRect();
    const cx = clientX ?? box.left + box.width / 2;
    const cy = clientY ?? box.top + box.height / 2;
    const k = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, view.current.k * factor));
    const w = toWorld(cx, cy);
    view.current = { k, x: cx - box.left - w.x * k, y: cy - box.top - w.y * k };
    applyView();
  }

  const drag = useRef<
    | { kind: 'node'; node: SimNode; dx: number; dy: number; wasPinned: boolean; px: number; py: number; moved: boolean }
    | { kind: 'pan'; sx: number; sy: number; px: number; py: number; moved: boolean }
    | null
  >(null);

  const nodeFromEvent = (target: EventTarget) => {
    const el = (target as Element).closest?.('[data-slug]');
    return el ? sim?.bySlug.get(el.getAttribute('data-slug')!) ?? null : null;
  };

  const onPointerDown = (e: PointerEvent<SVGSVGElement>) => {
    if (e.button !== 0) return;
    stopTween();
    const node = nodeFromEvent(e.target);
    if (node) {
      const w = toWorld(e.clientX, e.clientY);
      drag.current = {
        kind: 'node', node, dx: node.x - w.x, dy: node.y - w.y, wasPinned: node.pinned, px: e.clientX, py: e.clientY, moved: false,
      };
      node.pinned = true;
      alphaTarget.current = 0.3;
      reheat(0.3);
    } else {
      drag.current = {
        kind: 'pan', sx: e.clientX - view.current.x, sy: e.clientY - view.current.y, px: e.clientX, py: e.clientY, moved: false,
      };
      svgRef.current?.classList.add('graph-panning');
    }
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    const d = drag.current;
    if (!d) {
      const node = nodeFromEvent(e.target);
      setHover(node?.slug ?? null);
      return;
    }
    if (!d.moved) {
      if (Math.hypot(e.clientX - d.px, e.clientY - d.py) < CLICK_SLOP_PX) return;
      d.moved = true;
    }
    if (d.kind === 'pan') {
      view.current = { ...view.current, x: e.clientX - d.sx, y: e.clientY - d.sy };
      applyView();
    } else {
      const w = toWorld(e.clientX, e.clientY);
      d.node.x = w.x + d.dx;
      d.node.y = w.y + d.dy;
    }
  };

  // `click` is false when the browser takes the pointer away (pointercancel, lost capture)
  const endDrag = (click: boolean) => {
    const d = drag.current;
    drag.current = null;
    if (!d) return;
    if (d.kind === 'pan') {
      svgRef.current?.classList.remove('graph-panning');
      if (!d.moved && click) setSelected(null);
      return;
    }
    alphaTarget.current = 0;
    if (!d.moved) {
      d.node.pinned = d.wasPinned; // a click selects without pinning
      if (click) setSelected(d.node.slug);
    }
    setPinTick((t) => t + 1);
  };

  const unpinAll = () => {
    sim?.nodes.forEach((n) => (n.pinned = false));
    setPinTick((t) => t + 1);
    reheat();
  };

  const relayout = () => {
    if (!sim) return;
    sim.nodes.forEach((n) => {
      const angle = Math.random() * Math.PI * 2;
      n.x = Math.cos(angle) * 200;
      n.y = Math.sin(angle) * 200;
      n.pinned = false;
    });
    setPinTick((t) => t + 1);
    alpha.current = 1;
    fitted.current = false;
  };

  // reads refs: a search answer may arrive after the graph or the hidden types changed
  const focusNode = (slug: string) => {
    const node = simRef.current?.bySlug.get(slug);
    if (!node) return;
    const shown = hiddenRef.current;
    if (shown.has(node.type)) onHiddenChange(new Set([...shown].filter((t) => t !== node.type)));
    setSelected(slug);
    centreOn(node);
  };

  const q = query.trim();
  const queryRef = useRef(q);
  queryRef.current = q;
  const ready = !!sim;
  const match = useMemo(() => (sim ? findNode(sim.nodes, q, hidden) : null), [sim, q, hidden]);
  const hasMatch = !!match;
  // typing selects the best loaded match right away; a graph loaded by a search selects its own centre
  useEffect(() => {
    if (match) focusNode(match.slug);
  }, [q, ready]);

  const lookUp = async (text: string) => {
    try {
      const res = await rpc.call<{ items: WikiPageItem[] }>('wiki.pages', { kb_id: kbId, q: text, limit: 5 });
      if (queryRef.current !== text) return;
      const hit = pickSearchHit(res.items, text);
      if (!hit) return setLookup({ q: text, state: 'none' });
      if (simRef.current?.bySlug.has(hit.slug)) {
        setLookup(null);
        focusNode(hit.slug);
        return;
      }
      const near = await rpc.call<WikiGraph>('wiki.graph', { kb_id: kbId, center: hit.slug, limit: AROUND_LIMIT });
      if (queryRef.current !== text) return;
      if (!near.nodes.some((n) => n.slug === hit.slug)) return setLookup({ q: text, state: 'outside', slug: hit.slug, title: hit.title });
      setLookup(null);
      around.current = hit.slug;
      searchCentre.current = hit.slug;
      setGraph(near);
    } catch (err) {
      if (queryRef.current === text) setLookup(null);
      notify(errorText(err), true);
    }
  };

  // no loaded node matches: look the text up among all pages
  useEffect(() => {
    if (!q || !ready || hasMatch) {
      setLookup(null);
      return;
    }
    setLookup({ q, state: 'searching' });
    const timer = window.setTimeout(() => void lookUp(q), LOOKUP_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [q, ready, hasMatch]);

  // an emptied search goes back to the overview, which opens on its most-linked node again
  useEffect(() => {
    if (q || !around.current || !overview.current) return;
    around.current = null;
    setGraph(overview.current);
  }, [q]);

  useEffect(() => {
    const type = selected ? sim?.bySlug.get(selected)?.type : undefined;
    if (type && hidden.has(type)) setSelected(null);
  }, [hidden, selected, sim]);

  if (!graph || !sim) {
    return (
      <div className="empty">
        <Spinner size={18} />
      </div>
    );
  }
  if (!sim.nodes.length) return <Empty title="还没有页面" />;

  const focus = selected ?? hover;
  const near = focus ? new Set([focus, ...(sim.neighbors.get(focus) ?? [])]) : null;
  const selectedNode = selected ? sim.bySlug.get(selected) : undefined;
  const nodeState = (n: SimNode) =>
    [
      near && !near.has(n.slug) && n !== match ? 'wiki-node-dim' : '',
      near?.has(n.slug) && n.slug !== focus ? 'wiki-node-near' : '',
      n.slug === focus ? 'wiki-node-focus' : '',
      n.slug === selected ? 'wiki-node-selected' : '',
      n === match ? 'wiki-node-match' : '',
      n.pinned ? 'wiki-node-pinned' : '',
      n.degree < sim.labelDegree && !near?.has(n.slug) && n !== match ? 'wiki-node-minor' : '',
    ]
      .filter(Boolean)
      .join(' ');
  const track = (els: Map<string, SVGGElement>, n: SimNode, el: SVGGElement | null) => {
    if (!el) {
      els.delete(n.slug);
      return;
    }
    els.set(n.slug, el);
    el.setAttribute('transform', `translate(${n.x},${n.y})`);
  };
  const pill = (n: SimNode) => {
    const text = shortTitle(n.title);
    const big = n.slug === selected;
    const ring = big || n === match;
    const h = big ? 32 : 24;
    const pad = big ? 14 : 12;
    const w = pillWidth(text, big);
    return (
      <g className="wiki-pill" transform={`scale(${labelScale(view.current.k)})`}>
        {ring ? <rect className="wiki-pill-ring" x={-w / 2 - 5} y={-h / 2 - 5} width={w + 10} height={h + 10} rx={h / 2 + 5} /> : null}
        <rect className="wiki-pill-body" x={-w / 2} y={-h / 2} width={w} height={h} rx={h / 2} />
        <circle cx={-w / 2 + pad} cy={0} r={big ? 4.5 : 3.5} />
        <text x={-w / 2 + pad + 8} y={big ? 5 : 4}>
          {text}
        </text>
      </g>
    );
  };

  return (
    <div className="wiki-graph-split">
      <div className="wiki-graph">
        <svg
          ref={svgRef}
          role="img"
          aria-label="Wiki 链接图谱"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={() => endDrag(true)}
          onPointerCancel={() => endDrag(false)}
          onLostPointerCapture={() => endDrag(false)}
          onPointerLeave={() => !drag.current && setHover(null)}
          onDoubleClick={(e) => {
            const node = nodeFromEvent(e.target);
            if (node) onOpen(node.slug);
            else unpinAll();
          }}
        >
          <g ref={viewportRef}>
            <g>
              {sim.edges.map((e, i) => {
                if (hidden.has(e.source.type) || hidden.has(e.target.type)) return null;
                const lit = !!focus && (e.source.slug === focus || e.target.slug === focus);
                return (
                  <path
                    key={i}
                    ref={(el) => {
                      edgeEls.current[i] = el;
                      el?.setAttribute('d', edgePath(e));
                    }}
                    className={`wiki-edge ${lit ? 'wiki-edge-lit' : focus ? 'wiki-edge-dim' : ''}`}
                  />
                );
              })}
            </g>
            <g>
              {sim.nodes.map((n) => {
                if (hidden.has(n.type)) return null;
                return (
                  <g
                    key={n.slug}
                    data-slug={n.slug}
                    ref={(el) => track(nodeEls.current, n, el)}
                    className={`wiki-node ${nodeState(n)}`}
                    style={{ color: NODE_COLOR[n.type] }}
                  >
                    <circle className="wiki-node-halo" r={n.r + 8} />
                    <circle className="wiki-node-body" r={n.r} />
                    <circle className="wiki-node-gloss" r={n.r * 0.35} cx={-n.r * 0.3} cy={-n.r * 0.35} />
                  </g>
                );
              })}
            </g>
            {/* labels sit in their own layer so no node is drawn over them */}
            <g>
              {sim.nodes.map((n) => {
                if (hidden.has(n.type)) return null;
                return (
                  <g
                    key={n.slug}
                    data-slug={n.slug}
                    ref={(el) => track(labelEls.current, n, el)}
                    className={`wiki-label ${nodeState(n)}`}
                    style={{ color: NODE_COLOR[n.type] }}
                  >
                    {pill(n)}
                  </g>
                );
              })}
            </g>
          </g>
        </svg>

        <div className="graph-panel graph-search">
          <Search size={14} />
          <input
            placeholder="搜索节点"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && match && focusNode(match.slug)}
          />
          {lookup?.q === q && lookup.state === 'searching' ? <Spinner size={12} /> : null}
        </div>
        {lookup?.q === q && lookup.state !== 'searching' ? (
          <div className="graph-panel graph-search-note">
            {lookup.state === 'none' ? (
              '没有匹配的页面'
            ) : (
              <>
                <span>「{lookup.title}」不在图谱中</span>
                <button onClick={() => onOpen(lookup.slug!)}>打开页面</button>
              </>
            )}
          </div>
        ) : null}
        <div className="graph-panel graph-tools">
          <button className="icon-btn" title="放大" aria-label="放大" onClick={() => zoomAt(1.3)}>
            <ZoomIn size={15} />
          </button>
          <button className="icon-btn" title="缩小" aria-label="缩小" onClick={() => zoomAt(1 / 1.3)}>
            <ZoomOut size={15} />
          </button>
          <button className="icon-btn" title="适应画布" aria-label="适应画布" onClick={() => fit()}>
            <Maximize size={15} />
          </button>
          <button className="icon-btn" title="重新布局" aria-label="重新布局" onClick={relayout}>
            <Shuffle size={15} />
          </button>
          <button className="icon-btn" title="释放所有固定节点" aria-label="释放所有固定节点" onClick={unpinAll}>
            <PinOff size={15} />
          </button>
        </div>
      </div>
      {selectedNode ? (
        <NodeCard
          kbId={kbId}
          node={selectedNode}
          onClose={() => setSelected(null)}
          onDoc={onDoc}
          onOpen={() => onOpen(selectedNode.slug)}
          onPick={(slug) => (sim.bySlug.has(slug) ? focusNode(slug) : onOpen(slug))}
          onFocus={() => fit([selectedNode, ...[...(sim.neighbors.get(selectedNode.slug) ?? [])].map((s) => sim.bySlug.get(s)!)])}
        />
      ) : null}
    </div>
  );
}
