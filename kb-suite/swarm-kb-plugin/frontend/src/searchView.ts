// Search results: pure display decisions, type-only imports (node tests load this file directly).
import type { SearchHit, SearchTrace } from './types';

export function searchNotice(busy: boolean, error: string | null, warnings: string[]) {
  if (busy) return null;
  if (error) return { kind: 'error', text: error } as const;
  return warnings.length ? { kind: 'warning', text: warnings.join('\n') } as const : null;
}

const RECALL: [string, string][] = [
  ['vector', '向量召回'],
  ['keyword', '关键词召回'],
  ['question_vector', '问题向量'],
  ['wiki_vector', 'Wiki 向量'],
  // DA: hits per level, and its Wiki pages
  ['L0', '摘要召回'],
  ['L1', '概览召回'],
  ['L2', '全文召回'],
  ['wiki', 'Wiki 召回'],
  // WeKnora adapter: passages holding an identifier from the query
  ['exact', '编号命中'],
];
const AFTER: [string, string][] = [
  ['fused', '融合后'],
  ['after_rerank', '重排过阈值'],
  ['returned', '返回'],
];

export type FunnelStage = { key: string; label: string; count: number };

/**
 * The recall counts that found something, then what is left after each step; 重排过阈值 only when the search reranked.
 * A backend may count only some of the stages: the others are left out.
 */
export function funnelOf(trace: Pick<SearchTrace, 'counts' | 'reranked'>): { recall: FunnelStage[]; steps: FunnelStage[] } {
  const counts = trace.counts ?? {};
  const count = (k: string) => (Number.isFinite(counts[k]) ? counts[k] : undefined);
  const stage = ([key, label]: [string, string]) => ({ key, label, count: counts[key] });
  return {
    recall: RECALL.filter(([k]) => (count(k) ?? 0) > 0).map(stage),
    steps: AFTER.filter(([k]) => {
      const n = count(k);
      if (n === undefined || (k === 'after_rerank' && !trace.reranked)) return false;
      return n > 0 || k === 'fused' || k === 'returned';
    }).map(stage),
  };
}

/** The note after the funnel: whether it reranked, then the expanded queries and the time when the backend tells them. */
export function traceNote(trace: Pick<SearchTrace, 'reranked' | 'variants' | 'elapsed_ms'>): { key: string; text: string; title?: string }[] {
  const note: { key: string; text: string; title?: string }[] = [{ key: 'rerank', text: trace.reranked ? '已重排' : '未重排' }];
  const variants = Array.isArray(trace.variants) ? trace.variants : [];
  if (variants.length) note.push({ key: 'variants', text: `扩展查询 ${variants.length} 个`, title: variants.join(' / ') });
  if (typeof trace.elapsed_ms === 'number' && Number.isFinite(trace.elapsed_ms)) note.push({ key: 'elapsed', text: `${Math.round(trace.elapsed_ms)} ms` });
  return note;
}

const WIKI_TYPE: Record<string, string> = { summary: '文档', entity: '实体', concept: '概念', index: '索引' };

/** Wiki · 类型 · 整理自 N 篇文档, leaving out an unknown type and a count of 0. */
export function wikiMeta(pageType: string | null | undefined, sources: number): string {
  return ['Wiki', WIKI_TYPE[pageType ?? ''] ?? '', sources > 0 ? `整理自 ${sources} 篇文档` : ''].filter(Boolean).join(' · ');
}

/** The type tag of a file from its name: the extension in capitals, at most 4 letters; '' without one. */
export function fileTag(fileName: string | null | undefined): string {
  const m = /\.([a-z0-9]{1,5})$/i.exec((fileName ?? '').trim());
  return m ? m[1].toUpperCase().slice(0, 4) : '';
}

const two = (v: number | null | undefined) => (v === null || v === undefined ? '—' : v.toFixed(2));

/** 相关度, 向量, 关键词 and 重排 scores in one line. */
export function scoreText(hit: Pick<SearchHit, 'relevance' | 'scores'>): string {
  const s = hit.scores;
  return [`相关度 ${two(hit.relevance)}`, `向量 ${two(s?.vector)}`, `关键词 ${two(s?.keyword)}`, `重排 ${two(s?.rerank)}`].join(' · ');
}

/**
 * A snippet as plain text: Markdown marks (headings, quotes, bullets, rules, table pipes and separator rows,
 * bold, strike, code ticks, link syntax) and blank lines removed; `core` is moved to the same characters.
 */
export function plainSnippet(text: string, core?: readonly [number, number] | null): { text: string; core: [number, number] | null } {
  const drop = new Uint8Array(text.length);
  const cut = (from: number, to: number) => drop.fill(1, from, Math.min(to, text.length));
  const each = (re: RegExp, fn: (m: RegExpExecArray) => void) => {
    for (let m = re.exec(text); m; m = re.exec(text)) {
      fn(m);
      if (!m[0]) re.lastIndex += 1;
    }
  };
  const whole = (m: RegExpExecArray) => cut(m.index, m.index + m[0].length);
  each(/^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$/gm, whole);
  each(/^[ \t]*\|?(?:[ \t]*:?-{2,}:?[ \t]*\|)+(?:[ \t]*:?-{2,}:?[ \t]*)?$/gm, whole);
  each(/^[ \t]*(?:>[ \t]?)*(?:#{1,6}[ \t]+|[-*+][ \t]+)?/gm, whole);
  each(/^([ \t]*\|[ \t]*)(.*?)([ \t]*\|[ \t]*)$/gm, (m) => {
    cut(m.index, m.index + m[1].length);
    cut(m.index + m[0].length - m[3].length, m.index + m[0].length);
  });
  each(/\*\*|__|~~|`+/g, whole);
  each(/(?<![\w*])\*(?=[^\s*])[^*\n]*?[^\s*]?\*(?![\w*])/g, (m) => {
    cut(m.index, m.index + 1);
    cut(m.index + m[0].length - 1, m.index + m[0].length);
  });
  each(/(!?\[)([^\]\n]*)(\]\([^)\n]*\))/g, (m) => {
    cut(m.index, m.index + m[1].length);
    cut(m.index + m[1].length + m[2].length, m.index + m[0].length);
  });
  // lines left with nothing to read go, newline and all
  let start = 0;
  for (let i = 0; i <= text.length; i += 1) {
    if (i < text.length && text[i] !== '\n') continue;
    let blank = true;
    for (let j = start; j < i && blank; j += 1) blank = Boolean(drop[j]) || /\s/.test(text[j]);
    if (blank) cut(start, i + 1);
    start = i + 1;
  }
  let out = '';
  const pos: number[] = [];
  for (let i = 0; i < text.length; i += 1) {
    pos.push(out.length);
    if (!drop[i]) out += text[i];
  }
  pos.push(out.length);
  const lead = out.length - out.trimStart().length;
  const plain = out.trim();
  if (!core) return { text: plain, core: null };
  const at = (n: number) => Math.max(0, Math.min(plain.length, pos[Math.max(0, Math.min(n, text.length))] - lead));
  const [a, b] = [at(core[0]), at(core[1])];
  return { text: plain, core: a < b ? [a, b] : null };
}

// words a reader would not look for in the text
const STOP_WORDS = new Set(
  ('a an and are as at be by can did do does for from how in is it of on or that the this to was were what when where which who why with ' +
    '为什么 是不是 有没有 有哪些 怎么样 什么 怎么 怎样 如何 多少 哪些 哪个 哪里 是否 为何 可以 能否 需要 应该 请问 一下 以及 或者 还是 关于')
    .split(' '),
);
const CJK_STOPS = [...STOP_WORDS].filter((w) => /^[\u4e00-\u9fff]+$/.test(w)).sort((a, b) => b.length - a.length);
const PARTICLE = '的了吗呢吧啊和与及或是被把都也还并而';
const CJK_RUN = /[\u3400-\u9fff\uf900-\ufaff]+/g;
// a word or number, joined parts like v2.1 or A-04 kept together; or a run of other letters (CJK and the like)
const TOKEN = /[a-z0-9]+(?:[-._/][a-z0-9]+)*|[^\s\p{P}\p{S}a-z0-9]+/giu;
/** the longest part of a CJK run taken as one term; its shorter parts are terms too */
const MAX_CJK_TERM = 8;
const MAX_TERMS = 200;

/**
 * The query's terms to mark in a hit that does not say which part matched, longest first: the query split on spaces and
 * punctuation into words, numbers and CJK runs of 2+ characters. A CJK run has no spaces to split on, so
 * every part of 2 to 8 characters is a term, except question and function words and parts starting or ending with a particle.
 */
export function queryTerms(query: string): string[] {
  const terms = new Set<string>();
  const add = (term: string) => {
    if (term.length >= 2 && !STOP_WORDS.has(term.toLowerCase())) terms.add(term);
  };
  for (const token of query.match(TOKEN) ?? []) {
    add(token);
    if (/^[a-z0-9]/i.test(token)) {
      for (const word of token.split(/[-._/]/)) add(word);
      continue;
    }
    for (const run of token.match(CJK_RUN) ?? []) {
      let parts = [run];
      for (const stop of CJK_STOPS) parts = parts.flatMap((p) => p.split(stop));
      for (const part of parts) {
        for (let size = Math.min(part.length, MAX_CJK_TERM); size >= 2; size -= 1) {
          for (let at = 0; at + size <= part.length; at += 1) {
            const term = part.slice(at, at + size);
            if (!PARTICLE.includes(term[0]) && !PARTICLE.includes(term[term.length - 1])) add(term);
          }
        }
      }
    }
  }
  return [...terms].sort((a, b) => b.length - a.length).slice(0, MAX_TERMS);
}

const WORD_CHAR = /[a-z0-9]/i;

/**
 * Where `terms` (longest first) occur in `text`, as sorted, non-overlapping `[start, end)` ranges, at most `max`; a longer
 * term claims its characters first, case is ignored, and a term starting or ending with a letter or digit must not run
 * into another one there.
 */
export function termRanges(text: string, terms: readonly string[], max = 40): [number, number][] {
  const lower = text.toLowerCase();
  const hay = lower.length === text.length ? lower : text;
  const taken = new Uint8Array(text.length);
  const out: [number, number][] = [];
  for (const term of terms) {
    if (out.length >= max) break;
    const needle = hay === lower ? term.toLowerCase() : term;
    if (!needle) continue;
    const openStart = WORD_CHAR.test(needle[0]);
    const openEnd = WORD_CHAR.test(needle[needle.length - 1]);
    for (let at = hay.indexOf(needle); at >= 0 && out.length < max; at = hay.indexOf(needle, at + 1)) {
      const end = at + needle.length;
      if (openStart && at > 0 && WORD_CHAR.test(hay[at - 1])) continue;
      if (openEnd && end < hay.length && WORD_CHAR.test(hay[end])) continue;
      if (taken.subarray(at, end).some(Boolean)) continue;
      taken.fill(1, at, end);
      out.push([at, end]);
    }
  }
  return out.sort((a, b) => a[0] - b[0]);
}
