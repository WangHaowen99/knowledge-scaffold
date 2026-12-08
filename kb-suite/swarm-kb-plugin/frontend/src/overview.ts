// What the knowledge base home shows: the pipeline numbers and the documents by status.
import type { Tone } from './format';
import type { FolderItem, KbStats } from './types';

/** parse_status values the document list filters by */
export type StatusKey = 'completed' | 'processing' | 'pending' | 'failed' | 'cancelled';

export interface StatusSegment {
  key: StatusKey;
  label: string;
  value: number;
  tone: Tone;
}

type Counts = Pick<FolderItem, 'completed' | 'processing' | 'queued' | 'failed' | 'cancelled'>;

/**
 * Completed, processing, queued, failed (and cancelled when there are any).
 * ``processing`` from the backend includes the queued documents; queued is shown on its own when the backend
 * reports it, otherwise it stays inside processing.
 */
export function statusSegments(stats: Counts): StatusSegment[] {
  const queued = stats.queued;
  const segments: StatusSegment[] = [
    { key: 'completed', label: '已完成', value: stats.completed ?? 0, tone: 'success' },
    { key: 'processing', label: '处理中', value: Math.max(0, (stats.processing ?? 0) - (queued ?? 0)), tone: 'info' },
  ];
  if (queued !== undefined) segments.push({ key: 'pending', label: '排队中', value: queued, tone: 'neutral' });
  segments.push({ key: 'failed', label: '失败', value: stats.failed ?? 0, tone: 'danger' });
  if (stats.cancelled) segments.push({ key: 'cancelled', label: '已取消', value: stats.cancelled, tone: 'warning' });
  return segments;
}

export const STATUS_OPTIONS: [StatusKey | '', string][] = [
  ['', '全部状态'],
  ['completed', '已完成'],
  ['processing', '处理中'],
  ['pending', '排队中'],
  ['failed', '失败'],
  ['cancelled', '已取消'],
];

export interface PipelineStep {
  label: string;
  /** missing: the feature is off (``off``) or the backend does not count it */
  value?: number;
  off?: boolean;
  /** the value is a lower bound */
  more?: boolean;
  hint?: string;
}

/** Whether a knowledge base has question generation and Wiki on; undefined where its backend does not say. */
export interface PipelineSwitches {
  questions?: boolean;
  wiki?: boolean;
  /** Wiki pages counted from the Wiki status, for backends whose statistics leave them out */
  wikiPages?: number;
  /** the Wiki status counted only some of the pages */
  wikiPartial?: boolean;
}

function counted(label: string, value: number | undefined, enabled: boolean | undefined, feature: string, missing: string): PipelineStep {
  if (enabled === false && !value) return { label, off: true, hint: `这个知识库没有开启${feature}` };
  if (value !== undefined) return { label, value };
  return { label, hint: missing };
}

/** 文档 → 分块 → 生成问题 → Wiki 页, always all four: a step whose feature is off says so, one its backend does not count shows a dash. */
export function pipelineSteps(stats: KbStats, switches: PipelineSwitches): PipelineStep[] {
  return [
    { label: '文档', value: stats.documents },
    stats.chunks !== undefined ? { label: '分块', value: stats.chunks } : { label: '分块', hint: '这个知识后端不按分块统计' },
    counted('生成问题', stats.questions, switches.questions, '生成问题', '这个知识后端不统计生成的问题'),
    {
      ...counted('Wiki 页', stats.wiki_pages ?? switches.wikiPages, switches.wiki, ' Wiki', '这个知识后端没有提供 Wiki 页数'),
      ...(stats.wiki_pages === undefined && switches.wikiPartial && switches.wikiPages !== undefined
        ? { more: true, hint: '知识后端只数到这么多页，实际更多' }
        : {}),
    },
  ];
}

export interface RingArc {
  key: StatusKey;
  tone: Tone;
  /** where the arc starts and how long it is, as fractions of the circle */
  start: number;
  length: number;
}

/** The status ring: one arc per non-empty segment, in order, together making the whole circle. */
export function ringArcs(segments: StatusSegment[]): RingArc[] {
  const total = segments.reduce((n, s) => n + s.value, 0);
  if (!total) return [];
  let start = 0;
  return segments
    .filter((s) => s.value > 0)
    .map((s) => {
      const arc = { key: s.key, tone: s.tone, start, length: s.value / total };
      start += arc.length;
      return arc;
    });
}

/** Completed share as a whole percentage, rounded down so that 100% means every document is done. */
export function completedPercent(segments: StatusSegment[]): number | null {
  const total = segments.reduce((n, s) => n + s.value, 0);
  if (!total) return null;
  return Math.floor(((segments.find((s) => s.key === 'completed')?.value ?? 0) / total) * 100);
}

export interface FolderBadge {
  tone: Tone;
  label: string;
  busy?: boolean;
}

/** The tags of a folder card: failures, work in progress and queued ones side by side, or 全部完成. */
export function folderStates(item: FolderItem): FolderBadge[] {
  const queued = item.queued ?? 0;
  const running = Math.max(0, (item.processing ?? 0) - queued);
  const out: FolderBadge[] = [];
  if (running) out.push({ tone: 'info', label: `处理中 ${running}`, busy: true });
  if (queued) out.push({ tone: 'neutral', label: `排队中 ${queued}` });
  if (item.failed) out.push({ tone: 'danger', label: `失败 ${item.failed}` });
  if (!out.length && item.completed !== undefined && item.completed === item.documents && item.documents > 0) {
    out.push({ tone: 'success', label: '全部完成' });
  }
  return out;
}

/** The one tag a compact folder row has room for: failures first, then work in progress, then all done. */
export function folderState(item: FolderItem): { tone: Tone; label: string } | null {
  const states = folderStates(item);
  const pick = states.find((s) => s.tone === 'danger') ?? states[0];
  return pick ? { tone: pick.tone, label: pick.label } : null;
}

/** File types by count, largest first, at most ``limit``. */
export function topTypes(types: Record<string, number> | undefined, limit = 3): [string, number][] {
  return Object.entries(types ?? {})
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, limit);
}

const TYPE_GROUPS: { key: string; label: string; types: string[] }[] = [
  { key: 'pdf', label: 'PDF', types: ['pdf'] },
  { key: 'doc', label: 'Word', types: ['doc', 'docx', 'wps', 'rtf', 'odt'] },
  { key: 'xls', label: 'Excel', types: ['xls', 'xlsx', 'csv', 'et', 'ods'] },
  { key: 'ppt', label: 'PPT', types: ['ppt', 'pptx', 'dps', 'odp'] },
  { key: 'img', label: '图片', types: ['png', 'jpg', 'jpeg', 'gif', 'bmp', 'tif', 'tiff', 'webp'] },
  { key: 'web', label: '网页', types: ['html', 'htm', 'web', 'url'] },
  { key: 'md', label: 'Markdown', types: ['md', 'markdown'] },
  { key: 'txt', label: '文本', types: ['txt', 'json', 'xml', 'yaml', 'yml'] },
];

/** File types folded into kinds (PDF, Word, Excel …) by count, largest first, at most ``limit``; unknown types stand alone. */
export function typeGroups(types: Record<string, number> | undefined, limit = 3): { key: string; label: string; n: number }[] {
  const groups = new Map<string, { key: string; label: string; n: number }>();
  for (const [type, n] of Object.entries(types ?? {})) {
    const kind = type.toLowerCase();
    const group = TYPE_GROUPS.find((g) => g.types.includes(kind)) ?? { key: kind, label: kind.toUpperCase(), types: [] };
    const cur = groups.get(group.key) ?? { key: group.key, label: group.label, n: 0 };
    cur.n += n;
    groups.set(group.key, cur);
  }
  return [...groups.values()].sort((a, b) => b.n - a.n || a.label.localeCompare(b.label)).slice(0, limit);
}
