// Pure helpers for the Wiki tab and its graph.
import type { WikiPageItem, WikiPageType, WikiStatus } from './types';

export const PAGE_SIZE = 200;
/** the largest `limit` the backends accept for `wiki.pages` */
export const MAX_PAGE_LIMIT = 1000;

/** 全部: every page the backend counted, index pages included, so it matches the unfiltered list. */
export function totalPages(pages: WikiStatus['pages'] | undefined): number {
  return Object.values(pages ?? {}).reduce<number>((sum, n) => sum + (n ?? 0), 0);
}

/** The progress pill: documents still being generated, else queued jobs (backends that report only jobs). */
export function progressLabel(status: Pick<WikiStatus, 'documents' | 'pending_jobs'> | null): string | null {
  if (!status) return null;
  const docs = (status.documents.processing ?? 0) + (status.documents.pending ?? 0);
  if (docs > 0) return `生成中 ${docs} 篇`;
  return status.pending_jobs > 0 ? `${status.pending_jobs} 个任务` : null;
}

/** Graph type pills: a click on 全部 shows every type, a click on a type toggles it. */
export function toggleHidden(hidden: ReadonlySet<WikiPageType>, type: WikiPageType | 'all'): Set<WikiPageType> {
  if (type === 'all') return new Set();
  const next = new Set(hidden);
  if (next.has(type)) next.delete(type);
  else next.add(type);
  return next;
}

/** Appends a batch to the loaded pages, skipping slugs already there. */
export function appendPages(loaded: WikiPageItem[], batch: WikiPageItem[]): WikiPageItem[] {
  const seen = new Set(loaded.map((p) => p.slug));
  return [...loaded, ...batch.filter((p) => !seen.has(p.slug))];
}

/** Whether 加载更多 has anything to fetch; without a `total`, a full last batch means there may be more. */
export function hasMore(loaded: number, total: number | undefined, lastBatch: number, limit: number): boolean {
  return typeof total === 'number' ? loaded < total : lastBatch >= limit;
}

const WIKI_LINK = /\[\[([^[\]|\n]+?)(?:\|([^[\]\n]+?))?\]\]/g;
const MD_LINK = /!?\[([^\]]*)\]\([^)]*\)/g;
const flat = (text: string) =>
  text
    .replace(WIKI_LINK, (_, slug: string, label?: string) => label ?? slug)
    .replace(MD_LINK, '$1')
    .replace(/[#>*_`~|-]/g, '')
    .replace(/\s+/g, '');

/** Whether the page content already opens with its summary, so the summary is not shown twice. */
export function contentStartsWith(content: string, summary: string): boolean {
  const lead = flat(summary).replace(/(…|\.{3})+$/, '');
  if (!lead) return false;
  const withoutHeadings = content.replace(/^(\s*#{1,6}[^\n]*\n)+/, '');
  return flat(content).startsWith(lead) || flat(withoutHeadings).startsWith(lead);
}

/** The extension of a source document's file name, for its type tag; null when there is none. */
export function fileExt(fileName: string | null | undefined): string | null {
  const name = (fileName ?? '').trim();
  const dot = name.lastIndexOf('.');
  if (dot <= 0 || dot === name.length - 1) return null;
  const ext = name.slice(dot + 1).toLowerCase();
  return /^[a-z0-9]{1,5}$/.test(ext) ? ext : null;
}

/** v{version} · 自动生成|人工编辑 · 更新于 {time}, leaving out what the backend did not give. */
export function pageMeta(
  page: { version?: number | null; last_edit_source?: string | null; updated_at?: string | null },
  formatTime: (value: string) => string,
): string[] {
  const parts: string[] = [];
  if (page.version) parts.push(`v${page.version}`);
  if (page.last_edit_source) parts.push(page.last_edit_source === 'user' ? '人工编辑' : '自动生成');
  const time = page.updated_at ? formatTime(page.updated_at) : '';
  if (time && time !== '—') parts.push(`更新于 ${time}`);
  return parts;
}

/**
 * What the tab draws: a plain spinner until the status is known (or failed to load), the
 * "not enabled" state when Wiki is off and there are no pages, else the pages.
 */
export function wikiPhase(
  status: Pick<WikiStatus, 'enabled'> | null,
  pages: readonly unknown[] | null,
  statusFailed: boolean,
): 'loading' | 'off' | 'ready' {
  if (!status) return statusFailed ? 'ready' : 'loading';
  if (status.enabled) return 'ready';
  if (pages === null) return 'loading';
  return pages.length ? 'ready' : 'off';
}

/** The first page of a list, kept for the next visit; what was cut off counts as more to load. */
export function firstPage(items: WikiPageItem[], more: boolean): { items: WikiPageItem[]; more: boolean } {
  return { items: items.slice(0, PAGE_SIZE), more: more || items.length > PAGE_SIZE };
}

/** A source document's folder as `a / b`; '' at the top level or when the backend does not tell. */
export function folderLabel(path: string | null | undefined): string {
  return (path ?? '').replace(/\\/g, '/').split('/').filter(Boolean).join(' / ');
}

/** How well a title answers a search: 0 exact, 1 prefix, 2 anywhere in it, 3 not at all (case-insensitive). */
function titleRank(title: string, query: string): number {
  const t = title.toLowerCase();
  return t === query ? 0 : t.startsWith(query) ? 1 : t.includes(query) ? 2 : 3;
}

/** The loaded graph node a search selects: exact title, then title prefix, then anywhere in the title. */
export function findNode<T extends { title: string; type: WikiPageType }>(
  nodes: readonly T[],
  query: string,
  hidden: ReadonlySet<WikiPageType>,
): T | null {
  const q = query.trim().toLowerCase();
  if (!q) return null;
  let best: T | null = null;
  let bestRank = 3;
  for (const n of nodes) {
    if (hidden.has(n.type)) continue;
    const rank = titleRank(n.title, q);
    if (rank < bestRank) {
      best = n;
      bestRank = rank;
      if (rank === 0) break;
    }
  }
  return best;
}

/**
 * The `wiki.pages` result a graph search centres on: the closest title first (a summary or alias
 * match counts least), backend order among equals; index pages are not in the graph, so they come last.
 */
export function pickSearchHit<T extends { title: string; page_type: WikiPageType }>(items: readonly T[], query: string): T | null {
  const q = query.trim().toLowerCase();
  let best: T | null = null;
  let bestRank = Infinity;
  for (const p of items) {
    const rank = titleRank(p.title, q) + (p.page_type === 'index' ? 4 : 0);
    if (rank < bestRank) {
      best = p;
      bestRank = rank;
    }
  }
  return best;
}

/**
 * The node the graph opens on: the most links among the shown nodes of the loaded graph; ties go to the
 * higher overall degree, then the smaller slug, so the same graph always opens on the same node.
 */
export function mostLinked<T extends { slug: string; type: WikiPageType; degree: number }>(
  nodes: readonly T[],
  edges: readonly { source: T; target: T }[],
  hidden: ReadonlySet<WikiPageType>,
): T | null {
  const links = new Map<T, number>();
  for (const n of nodes) if (!hidden.has(n.type)) links.set(n, 0);
  for (const { source, target } of edges) {
    if (source === target || !links.has(source) || !links.has(target)) continue;
    links.set(source, links.get(source)! + 1);
    links.set(target, links.get(target)! + 1);
  }
  let best: T | null = null;
  let bestLinks = -1;
  for (const [n, count] of links) {
    const better =
      !best || count > bestLinks || (count === bestLinks && (n.degree > best.degree || (n.degree === best.degree && n.slug < best.slug)));
    if (better) {
      best = n;
      bestLinks = count;
    }
  }
  return best;
}

/** The graph view: screen offset of the world origin and zoom. */
export type GraphView = { x: number; y: number; k: number };
type Size = { width: number; height: number };
/** A world point to keep on screen, at least `marginX`/`marginY` pixels inside the canvas edges. */
type KeepInView = { x: number; y: number; marginX: number; marginY: number };

// the offset that puts `at` (screen units from the origin) within [margin, size - margin], moving as little as possible
function nudge(offset: number, at: number, size: number, margin: number): number {
  if (size <= margin * 2) return size / 2 - at;
  const pos = at + offset;
  if (pos < margin) return margin - at;
  if (pos > size - margin) return size - margin - at;
  return offset;
}

/**
 * The view after the canvas was resized (the node column opening or closing): what was in the
 * middle stays in the middle, then the view moves just enough to keep `keep` on screen.
 */
export function resizedView(view: GraphView, before: Size, after: Size, keep?: KeepInView | null): GraphView {
  const next = { k: view.k, x: view.x + (after.width - before.width) / 2, y: view.y + (after.height - before.height) / 2 };
  if (!keep) return next;
  return {
    k: next.k,
    x: nudge(next.x, keep.x * next.k, after.width, keep.marginX),
    y: nudge(next.y, keep.y * next.k, after.height, keep.marginY),
  };
}
