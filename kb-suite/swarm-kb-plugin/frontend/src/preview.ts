// Original-file preview and evidence location: pure decisions, no runtime imports.
import type { DocumentItem } from './types';

export type PreviewKind = 'pdf' | 'image' | 'audio' | 'video' | 'docx' | 'pptx' | 'sheet' | 'csv' | 'html' | 'text' | 'none';

/** Files above this are offered for download only; nothing bigger is assembled in the page. */
export const MAX_PREVIEW_BYTES = 200 * 1024 * 1024;
/** One `docs.file_range` call. */
export const RANGE_BYTES = 8 * 1024 * 1024;
/** CSV and HTML are parsed whole in the page: bigger ones are offered for download (DA's limit). */
export const WHOLE_TEXT_MAX_BYTES = 10 * 1024 * 1024;
/** Text and Markdown are read this much at a time, 「加载下一段」 for more (DA's step). */
export const TEXT_STEP_BYTES = 256 * 1024;

const BY_EXT: Record<string, PreviewKind> = {
  pdf: 'pdf',
  docx: 'docx',
  pptx: 'pptx',
  xlsx: 'sheet', xls: 'sheet',
  csv: 'csv',
  html: 'html', htm: 'html',
  md: 'text', markdown: 'text', txt: 'text',
  png: 'image', jpg: 'image', jpeg: 'image', gif: 'image', webp: 'image', bmp: 'image', svg: 'image', avif: 'image',
  mp3: 'audio', wav: 'audio', m4a: 'audio', aac: 'audio', ogg: 'audio', oga: 'audio', flac: 'audio', opus: 'audio',
  mp4: 'video', webm: 'video', mov: 'video', m4v: 'video', ogv: 'video',
};

/** How a file can be shown, from its extension, or its content type when the extension says nothing. */
export function previewKind(fileType: string | null | undefined, contentType?: string | null): PreviewKind {
  const ext = (fileType ?? '').toLowerCase().replace(/^\./, '');
  if (BY_EXT[ext]) return BY_EXT[ext];
  const ct = (contentType ?? '').toLowerCase().split(';')[0].trim();
  if (ct === 'application/pdf') return 'pdf';
  if (ct === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document') return 'docx';
  if (ct === 'application/vnd.openxmlformats-officedocument.presentationml.presentation') return 'pptx';
  if (ct === 'text/csv') return 'csv';
  if (ct === 'text/html') return 'html';
  if (ct === 'text/markdown' || ct === 'text/plain') return 'text';
  for (const kind of ['image', 'audio', 'video'] as const) if (ct.startsWith(`${kind}/`)) return kind;
  return 'none';
}

/** The MIME type to give a Blob of this kind when the backend only says application/octet-stream. */
export function blobType(fileType: string | null | undefined, contentType: string | null | undefined): string {
  const ct = (contentType ?? '').split(';')[0].trim();
  if (ct && ct !== 'application/octet-stream') return ct;
  const ext = (fileType ?? '').toLowerCase();
  const known: Record<string, string> = {
    pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp',
    bmp: 'image/bmp', svg: 'image/svg+xml', avif: 'image/avif', mp3: 'audio/mpeg', wav: 'audio/wav', m4a: 'audio/mp4',
    aac: 'audio/aac', ogg: 'audio/ogg', oga: 'audio/ogg', flac: 'audio/flac', opus: 'audio/opus', mp4: 'video/mp4',
    webm: 'video/webm', mov: 'video/quicktime', m4v: 'video/mp4', ogv: 'video/ogg',
    docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', xls: 'application/vnd.ms-excel',
    csv: 'text/csv', html: 'text/html', htm: 'text/html', md: 'text/markdown', markdown: 'text/markdown', txt: 'text/plain',
  };
  return known[ext] ?? 'application/octet-stream';
}

/** `[begin, end)` split into calls of at most `size` bytes. */
export function rangeCalls(begin: number, end: number, size = RANGE_BYTES): { offset: number; length: number }[] {
  const out: { offset: number; length: number }[] = [];
  for (let offset = begin; offset < end; offset += size) out.push({ offset, length: Math.min(size, end - offset) });
  return out;
}

/**
 * CSS box of a bbox `[x0, y0, x1, y1]` (origin top-left) on a page drawn `page` pixels wide and high, at `scale` pixels
 * per PDF point. A bbox whose four values all lie in [0, 1] is in fractions of the page (WeKnora's parser, behind
 * WeKnora, gives those); any other is in PDF points.
 */
export function bboxStyle(
  bbox: number[] | null | undefined,
  scale: number,
  page: { width: number; height: number },
): { left: number; top: number; width: number; height: number } | null {
  if (!bbox || bbox.length !== 4 || bbox.some((v) => typeof v !== 'number' || !Number.isFinite(v))) return null;
  const [x0, y0, x1, y1] = bbox;
  const fractions = bbox.every((v) => v >= 0 && v <= 1);
  const sx = fractions ? page.width : scale;
  const sy = fractions ? page.height : scale;
  return {
    left: Math.min(x0, x1) * sx,
    top: Math.min(y0, y1) * sy,
    width: Math.abs(x1 - x0) * sx,
    height: Math.abs(y1 - y0) * sy,
  };
}

/** Where to take the reader: a PDF page (and box), a media time, or lines / a passage of the text. */
export interface Focus {
  /** Evidence line and page offsets only apply to this document build. */
  citation?: { kb: string; doc: string; version: string; build: string };
  page?: number;
  bbox?: number[];
  time?: number;
  lineStart?: number;
  lineEnd?: number;
  text?: string;
}

export function matchesCitation(
  doc: Pick<DocumentItem, 'id' | 'kb_id' | 'version_id' | 'build_id'>,
  citation: NonNullable<Focus['citation']>,
): boolean {
  return doc.id === citation.doc && doc.kb_id === citation.kb &&
    doc.version_id === citation.version && doc.build_id === citation.build;
}

type Locator = { page?: number | null; bbox?: number[] | null; line_start?: number | null; line_end?: number | null; time_start?: number | null };

/** A focus from evidence (or a hit's own locators): the first locator that says something, plus the line range. */
export function focusOf(source: {
  locators?: Locator[] | null;
  line_start?: number | null;
  line_end?: number | null;
  text?: string | null;
}): Focus {
  const focus: Focus = {};
  for (const loc of source.locators ?? []) {
    if (focus.page === undefined && typeof loc.page === 'number' && loc.page > 0) {
      focus.page = loc.page;
      if (Array.isArray(loc.bbox)) focus.bbox = loc.bbox;
    }
    if (focus.time === undefined && typeof loc.time_start === 'number') focus.time = loc.time_start;
    if (focus.lineStart === undefined && typeof loc.line_start === 'number') {
      focus.lineStart = loc.line_start;
      if (typeof loc.line_end === 'number') focus.lineEnd = loc.line_end;
    }
  }
  if (typeof source.line_start === 'number') {
    focus.lineStart = source.line_start;
    focus.lineEnd = typeof source.line_end === 'number' ? source.line_end : focus.lineEnd;
  }
  if (source.text?.trim()) focus.text = source.text.trim();
  return focus;
}

/** Whether a hit or chunk can be located: an anchor for the backend's evidence, or a page or line of its own. */
export function canLocate(anchorId: string | null | undefined, own: { locators?: Locator[] | null; line_start?: number | null }): boolean {
  return Boolean(anchorId) || Object.keys(focusOf(own)).length > 0;
}

/** Which drawer view shows a focus best for a file of `kind`; `file` only when the original can be shown. */
export function focusView(focus: Focus, kind: PreviewKind, canShowFile: boolean): 'file' | 'content' {
  if (canShowFile && kind === 'pdf' && focus.page !== undefined) return 'file';
  if (canShowFile && (kind === 'audio' || kind === 'video') && focus.time !== undefined) return 'file';
  return 'content';
}

/** Characters of a passage that are compared: one form per character (full-width folded, lower case), no whitespace. */
function comparable(text: string): { flat: string; at: number[] } {
  let flat = '';
  const at: number[] = [];
  for (let i = 0; i < text.length; i += 1) {
    for (const ch of text[i].normalize('NFKC').toLowerCase()) {
      if (/\s/.test(ch)) continue;
      flat += ch;
      at.push(i);
    }
  }
  return { flat, at };
}

// a quoted passage is split into clauses at punctuation and ellipses (a single "." stays: 4.2, 1.5%)
const CLAUSE_BREAK = /(?:\.{2,}|[\s,;:()!?[\]"'。、【】「」『』《》“”‘’—–])+/u;
const MIN_CLAUSE = 4;
const MAX_GAP = 30;

function occurrences(flat: string, probe: string, cap = 50): number[] {
  const out: number[] = [];
  for (let i = flat.indexOf(probe); i >= 0 && out.length < cap; i = flat.indexOf(probe, i + 1)) out.push(i);
  return out;
}

/** Clauses of the passage found in `flat`; a long clause not found as a whole is tried by halves. */
function clauseHits(flat: string, clause: string, id: number, depth = 0): { start: number; end: number; id: number }[] {
  const found = occurrences(flat, clause).map((start) => ({ start, end: start + clause.length, id }));
  if (found.length || depth >= 2 || clause.length < 3 * MIN_CLAUSE) return found;
  const half = Math.ceil(clause.length / 2);
  return [...clauseHits(flat, clause.slice(0, half), id, depth + 1), ...clauseHits(flat, clause.slice(half), id, depth + 1)];
}

/** [start, end) in `flat` where the passage is: as a whole, else the closest group of its clauses. */
function locatePassage(flat: string, passage: string): { start: number; end: number } | null {
  const whole = comparable(passage).flat;
  if (!whole) return null;
  const exact = flat.indexOf(whole);
  if (exact >= 0) return { start: exact, end: exact + whole.length };
  // provenance quotes are often notes around the words («（第 3 条，…）»): match clause by clause
  const clauses = [...new Set(whole.split(CLAUSE_BREAK).filter((c) => c.length >= MIN_CLAUSE))];
  const total = clauses.reduce((sum, c) => sum + c.length, 0);
  if (!total) return null;
  const hits = clauses.flatMap((c, id) => clauseHits(flat, c, id)).sort((a, b) => a.start - b.start);
  let best: { start: number; end: number; score: number } | null = null;
  let group: { start: number; end: number; score: number; seen: Map<number, number> } | null = null;
  for (const hit of hits) {
    if (!group || hit.start - group.end > MAX_GAP) group = { start: hit.start, end: hit.end, score: 0, seen: new Map() };
    group.end = Math.max(group.end, hit.end);
    // a clause counts once, by its longest part found here
    const length = hit.end - hit.start;
    const before = group.seen.get(hit.id) ?? 0;
    if (length > before) {
      group.score += length - before;
      group.seen.set(hit.id, length);
    }
    if (!best || group.score > best.score) best = { start: group.start, end: group.end, score: group.score };
  }
  return best && best.score >= Math.min(total, 10) ? { start: best.start, end: best.end } : null;
}

/** One stretch of a piece of text: characters [from, to) of piece `piece`. */
export interface PassageSpan {
  piece: number;
  from: number;
  to: number;
}

/**
 * Where a quoted passage lies in a text given as pieces (lines, PDF text items, DOM text nodes): the stretch of
 * each piece it covers, in order. Whitespace and full-width forms do not matter; a quote that is a note around
 * the words, or abridged with an ellipsis, is found by its clauses. Null when nothing convincing is there.
 */
export function findPassage(pieces: readonly string[], passage: string): PassageSpan[] | null {
  let flat = '';
  const pieceAt: number[] = [];
  const charAt: number[] = [];
  pieces.forEach((piece, p) => {
    const part = comparable(piece);
    flat += part.flat;
    for (const i of part.at) {
      pieceAt.push(p);
      charAt.push(i);
    }
  });
  const hit = locatePassage(flat, passage);
  if (!hit) return null;
  const [firstPiece, firstChar] = [pieceAt[hit.start], charAt[hit.start]];
  const [lastPiece, lastChar] = [pieceAt[hit.end - 1], charAt[hit.end - 1]];
  const spans: PassageSpan[] = [];
  for (let p = firstPiece; p <= lastPiece; p += 1) {
    const from = p === firstPiece ? firstChar : 0;
    const to = p === lastPiece ? lastChar + 1 : pieces[p].length;
    if (to > from) spans.push({ piece: p, from, to });
  }
  return spans;
}

/** 1-based line range of `passage` in `text` (see findPassage), or null. */
export function linesOf(text: string, passage: string): { from: number; to: number } | null {
  const spans = findPassage(text.split('\n'), passage);
  if (!spans) return null;
  return { from: spans[0].piece + 1, to: spans[spans.length - 1].piece + 1 };
}

/** A text item of pdf.js: its string, its transform in PDF space, its width in PDF units. */
export interface PdfTextRun {
  str: string;
  transform: number[];
  width: number;
}

function multiply(m: number[], n: number[]): number[] {
  return [
    m[0] * n[0] + m[2] * n[1],
    m[1] * n[0] + m[3] * n[1],
    m[0] * n[2] + m[2] * n[3],
    m[1] * n[2] + m[3] * n[3],
    m[0] * n[4] + m[2] * n[5] + m[4],
    m[1] * n[4] + m[3] * n[5] + m[5],
  ];
}

/**
 * The boxes `[x0, y0, x1, y1]` (PDF points, origin top-left, as bboxStyle takes) covering `passage` on a page, one
 * per line, from the page's text items and its scale-1 viewport transform. Null when the passage is not on the
 * page; rotated text is left out.
 */
export function passageBoxes(runs: readonly PdfTextRun[], viewport: number[], passage: string): number[][] | null {
  const spans = findPassage(runs.map((r) => r.str), passage);
  if (!spans) return null;
  const boxes: number[][] = [];
  for (const { piece, from, to } of spans) {
    const run = runs[piece];
    const [, b, c, d, e, f] = multiply(viewport, run.transform);
    if (Math.abs(b) > 1e-6 || Math.abs(c) > 1e-6 || !run.str.length) continue;
    const size = Math.abs(d);
    const width = run.width * Math.hypot(viewport[0], viewport[1]);
    const x0 = e + (width * from) / run.str.length;
    const x1 = e + (width * to) / run.str.length;
    // a glyph reaches about 0.88 of the font size above the baseline and 0.18 below it
    const box = [Math.min(x0, x1), f - size * 0.88, Math.max(x0, x1), f + size * 0.18];
    const line = boxes.find((o) => Math.abs(o[1] - box[1]) < size * 0.5 && box[0] - o[2] < size * 2 && o[0] - box[2] < size * 2);
    if (line) {
      line[0] = Math.min(line[0], box[0]);
      line[1] = Math.min(line[1], box[1]);
      line[2] = Math.max(line[2], box[2]);
      line[3] = Math.max(line[3], box[3]);
    } else {
      boxes.push(box);
    }
  }
  return boxes.length ? boxes : null;
}

/** Pages to look on for a passage: the given one first, then the ones next to it. */
export function pagesAround(page: number | undefined, count: number): number[] {
  if (!page || page < 1 || page > count) return [];
  return [page, page + 1, page - 1].filter((n) => n >= 1 && n <= count);
}

/**
 * The part of a long text to render so that `line` is inside: at most `limit` characters, cut at line
 * boundaries; `firstLine` is the 1-based number of its first line in the whole text.
 */
/**
 * Pictures held in the text as base64 (`![说明](data:image/…;base64,…)`) as「[图片]」or「[图片：说明]」, on the same
 * line so line numbers stay. One picture is tens of thousands of characters: cut by the text window it shows as code.
 */
export function withoutInlineImages(text: string): string {
  return text.replace(/!\[([^\]]*)\]\(data:[^)]*\)/g, (_m, alt: string) => (alt.trim() ? `[图片：${alt.trim()}]` : '[图片]'));
}

export function textWindow(text: string, limit: number, line?: number): { text: string; firstLine: number; truncated: boolean } {
  if (text.length <= limit) return { text, firstLine: 1, truncated: false };
  let start = 0;
  if (line !== undefined && line > 1) {
    let at = 0;
    for (let n = 1; n < line && at >= 0; n += 1) at = text.indexOf('\n', at) + 1 || -1;
    const target = at < 0 ? text.length : at;
    if (target > limit / 3) {
      start = text.lastIndexOf('\n', Math.max(0, target - Math.floor(limit / 3))) + 1;
    }
  }
  let end = Math.min(text.length, start + limit);
  if (end < text.length) end = text.lastIndexOf('\n', end) > start ? text.lastIndexOf('\n', end) : end;
  return { text: text.slice(start, end), firstLine: text.slice(0, start).split('\n').length, truncated: true };
}

/** Where the next text step starts after reading `received` bytes from `begin`; null at the end of the file. */
export function nextTextOffset(begin: number, received: number, total: number | null): number | null {
  const next = begin + received;
  if (total !== null) return next < total ? next : null;
  return received >= TEXT_STEP_BYTES ? next : null;
}
