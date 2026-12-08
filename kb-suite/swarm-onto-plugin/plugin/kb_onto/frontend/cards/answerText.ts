// The answer card's text as it comes from onto-hub, made fit to show: the consumer's citation markers
// `[ctx:<evidence id>]` become source labels at the end of their block (contract ontology-agent/v1 §6.3: cites
// are labels, not text), Markdown tables become tables, a lone `---` a rule and `> ` a quote. onto-hub sends a
// table as its own block with its rows on separate lines; an older onto-hub joined them into one line,
// `| a | b || --- | --- || 1 | 2 |`, so rows are also cut by the column count of the delimiter row.
import type { AnswerBlock, Cite } from './types';

export type Segment =
  | { kind: 'text'; text: string }
  | { kind: 'table'; head: string[]; rows: string[][] };

export interface AnswerPiece {
  kind: AnswerBlock['kind'] | 'quote' | 'hr';
  segments: Segment[];
  cites: Cite[];
  /** characters to type, for the typing pace */
  length: number;
}

// `[ctx:ev_1]`, `【ctx：ev_1, ev_2】`; the consumer was told to write them, onto-hub passes them through
const MARKER = /\s*[[【]\s*ctx\s*[:：]\s*([^\]】]*?)\s*[\]】]/g;
// a marker cut off by a length limit, at the very end
const CUT_MARKER = /\s*[[【]\s*ctx\s*[:：][^\]】]*$/;
const EVIDENCE_ID = /^ev_[0-9a-zA-Z]{6,64}$/;
const DELIMITER_ROW = /\|(?:[ \t]*:?-+:?[ \t]*\|)+/g;
const RULE = /^\s*(?:[-*_]\s*){3,}$/;
const QUOTE = /^\s*>\s?/;

/** The text without citation markers, and the evidence IDs they named (in order, once each). */
export function takeMarkers(text: string): { text: string; ids: string[] } {
  const ids: string[] = [];
  const clean = text.replace(MARKER, (_all, inner: string) => {
    for (const part of inner.split(/[,，;；\s]+/)) {
      const id = part.replace(/^ctx\s*[:：]\s*/, '');
      if (EVIDENCE_ID.test(id) && !ids.includes(id)) ids.push(id);
    }
    return '';
  });
  return { text: clean, ids };
}

/** Text for a one-line label (a conclusion's title): no markers, not even one cut off at the end. */
export function stripMarkers(text: string | undefined): string {
  return takeMarkers(text || '').text.replace(CUT_MARKER, '');
}

function cellsBetween(text: string, from: number, count: number): { cells: string[]; end: number } | null {
  // `from` is a pipe; read `count` cells, each up to the next pipe, on one line
  const cells: string[] = [];
  let at = from;
  for (let i = 0; i < count; i += 1) {
    const next = text.indexOf('|', at + 1);
    if (next < 0 || text.slice(at + 1, next).includes('\n')) return null;
    cells.push(text.slice(at + 1, next).trim());
    at = next;
  }
  return { cells, end: at + 1 };
}

/** The first table in `text`: where it starts and ends, its head and rows; null when there is none. */
function firstTable(text: string, from = 0): { start: number; end: number; head: string[]; rows: string[][] } | null {
  DELIMITER_ROW.lastIndex = from;
  for (let m = DELIMITER_ROW.exec(text); m; m = DELIMITER_ROW.exec(text)) {
    const columns = m[0].split('|').length - 2;
    // the head row ends right before the delimiter row (a line break, or nothing, in between)
    let close = m.index;
    while (close > 0 && /\s/.test(text[close - 1])) close -= 1;
    close -= 1;
    if (close < 0 || text[close] !== '|') continue;
    let open = close;
    let found = 0;
    while (found < columns && open > 0) {
      open -= 1;
      if (text[open] === '\n') break;
      if (text[open] === '|') found += 1;
    }
    if (found !== columns || text[open] !== '|') continue;
    const head = cellsBetween(text, open, columns);
    if (!head) continue;
    const rows: string[][] = [];
    let end = m.index + m[0].length;
    for (;;) {
      let at = end;
      while (at < text.length && /\s/.test(text[at])) at += 1;
      if (text[at] !== '|') break;
      const row = cellsBetween(text, at, columns);
      if (!row) break;
      rows.push(row.cells);
      end = row.end;
    }
    if (rows.length) return { start: open, end, head: head.cells, rows };
  }
  return null;
}

/** Text and tables, in order. */
export function splitTables(text: string): Segment[] {
  const out: Segment[] = [];
  let at = 0;
  for (let table = firstTable(text); table; table = firstTable(text, at)) {
    const before = text.slice(at, table.start).trim();
    if (before) out.push({ kind: 'text', text: before });
    out.push({ kind: 'table', head: table.head, rows: table.rows });
    at = table.end;
  }
  const rest = text.slice(at).trim();
  if (rest || !out.length) out.push({ kind: 'text', text: rest });
  return out;
}

const chars = (text: string) => [...text].length;
const rowLength = (row: string[]) => row.reduce((sum, cell) => sum + chars(cell), 0);

function segmentLength(segment: Segment): number {
  return segment.kind === 'text' ? chars(segment.text) : rowLength(segment.head) + segment.rows.reduce((sum, row) => sum + rowLength(row), 0);
}

/** The answer's blocks ready to show; a marker's evidence joins the block's labels when it is not there yet. */
export function prepareAnswer(blocks: AnswerBlock[]): AnswerPiece[] {
  return blocks.map((block) => {
    const { text, ids } = takeMarkers(block.text || '');
    const cites = [...(block.cites || [])];
    for (const id of ids) {
      if (!cites.some((cite) => cite.evidence_id === id)) cites.push({ kind: 'source', label: '', evidence_id: id });
    }
    if (RULE.test(text)) return { kind: 'hr', segments: [], cites, length: 0 };
    const quote = block.kind === 'p' && QUOTE.test(text);
    const segments = splitTables(quote ? text.replace(QUOTE, '') : text);
    const length = segments.reduce((sum, segment) => sum + segmentLength(segment), 0);
    return { kind: quote ? 'quote' : block.kind, segments, cites, length };
  });
}

export interface ShownPiece {
  piece: AnswerPiece;
  segments: Segment[];
  full: boolean;
}

/** The answer as far as `count` characters reach: text by the character, a table by the row. */
export function revealAnswer(pieces: AnswerPiece[], count: number): ShownPiece[] {
  const out: ShownPiece[] = [];
  let left = count;
  for (const piece of pieces) {
    // a rule shows once the text before it is out; anything else needs characters left
    if (left < 0 || (left === 0 && piece.length > 0)) break;
    const segments: Segment[] = [];
    for (const segment of piece.segments) {
      if (left <= 0) break;
      if (segment.kind === 'text') {
        segments.push({ kind: 'text', text: [...segment.text].slice(0, left).join('') });
        left -= chars(segment.text);
        continue;
      }
      let used = rowLength(segment.head);
      const rows: string[][] = [];
      for (const row of segment.rows) {
        if (used + rowLength(row) > left) break;
        used += rowLength(row);
        rows.push(row);
      }
      segments.push({ ...segment, rows });
      left -= segmentLength(segment);
    }
    out.push({ piece, segments, full: left >= 0 });
  }
  return out;
}
