// A deliberately small reader for the Markdown in ontology packages (front matter,
// headings, paragraphs, pipe tables, bullet lists, [[links]], **bold**, `code`,
// citations like "说明：资料.pdf 第 3 页"). It returns plain data; the page turns
// it into React elements, so package text is never injected as HTML.

export type Inline =
  | { t: 'text'; v: string }
  | { t: 'link'; v: string }
  | { t: 'b'; v: string }
  | { t: 'code'; v: string }
  | { t: 'cite'; file: string; loc: string };

export type Block =
  | { t: 'fm'; items: { key: string; value: string }[] }
  | { t: 'h1' | 'h2'; text: string }
  | { t: 'p'; inl: Inline[] }
  | { t: 'table'; head: Inline[][]; rows: Inline[][][] }
  | { t: 'ul'; items: Inline[][] };

const INLINE = /(\[\[[^\]]+\]\]|\*\*[^*]+\*\*|`[^`]+`)/g;

export function inline(text: string): Inline[] {
  const out: Inline[] = [];
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    const i = m.index ?? 0;
    if (i > last) out.push({ t: 'text', v: text.slice(last, i) });
    const tok = m[0];
    if (tok.startsWith('[[')) out.push({ t: 'link', v: tok.slice(2, -2).split('|')[0] });
    else if (tok.startsWith('**')) out.push({ t: 'b', v: tok.slice(2, -2) });
    else out.push({ t: 'code', v: tok.slice(1, -1) });
    last = i + tok.length;
  }
  if (last < text.length) out.push({ t: 'text', v: text.slice(last) });
  return out;
}

const DOC = /^(.*?)([^：:\s][^：:]*?\.(?:pdf|docx?|xlsx?|pptx?|csv))(?:\s+(.+))?$/i;

// "主要参数与启停条件：补水泵运行维护手册.pdf 第 3 页" → text + citation chip
export function listItem(text: string): Inline[] {
  const m = DOC.exec(text.trim());
  if (!m || /\[\[/.test(text)) return inline(text);
  const prefix = m[1].replace(/[：:]\s*$/, '').trim();
  const out: Inline[] = prefix ? [{ t: 'text', v: `${prefix} ` }] : [];
  out.push({ t: 'cite', file: m[2].trim(), loc: (m[3] ?? '').trim() });
  return out;
}

const FM_LABEL: Record<string, string> = { type: '类型', aliases: '别名', title: '标题' };

function frontMatter(lines: string[]): { key: string; value: string }[] {
  const items: { key: string; value: string }[] = [];
  for (const line of lines) {
    const m = /^([A-Za-z_][\w-]*):\s*(.*)$/.exec(line);
    if (!m) continue;
    let value = m[2].trim();
    const list = /^\[(.*)\]$/.exec(value);
    if (list) value = list[1].split(',').map((s) => s.trim()).filter(Boolean).join('、');
    items.push({ key: FM_LABEL[m[1]] ?? m[1], value });
  }
  return items;
}

function cells(line: string): string[] {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
}

const isTableLine = (l: string) => /^\s*\|/.test(l);
const isSeparator = (l: string) => /^\s*\|?\s*:?-{2,}/.test(l) && /^[\s|:-]+$/.test(l);

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n/g, '\n').split('\n');
  const blocks: Block[] = [];
  let i = 0;
  if (lines[0]?.trim() === '---') {
    const end = lines.indexOf('---', 1);
    if (end > 0) {
      blocks.push({ t: 'fm', items: frontMatter(lines.slice(1, end)) });
      i = end + 1;
    }
  }
  let sawTitle = false;
  while (i < lines.length) {
    const line = lines[i];
    const h = /^(#{1,6})\s+(.*)$/.exec(line);
    if (!line.trim()) {
      i += 1;
    } else if (h) {
      // the first "#" is the document title; later "#" headings are sections like "##"
      const level = h[1].length === 1 && !sawTitle ? 'h1' : 'h2';
      if (level === 'h1') sawTitle = true;
      blocks.push({ t: level, text: h[2].trim() });
      i += 1;
    } else if (isTableLine(line)) {
      const rows: string[][] = [];
      while (i < lines.length && isTableLine(lines[i])) {
        if (!isSeparator(lines[i])) rows.push(cells(lines[i]));
        i += 1;
      }
      const [head = [], ...body] = rows;
      blocks.push({ t: 'table', head: head.map(inline), rows: body.map((r) => r.map(inline)) });
    } else if (/^\s*[-*]\s+/.test(line)) {
      const items: Inline[][] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(listItem(lines[i].replace(/^\s*[-*]\s+/, '')));
        i += 1;
      }
      blocks.push({ t: 'ul', items });
    } else {
      const para: string[] = [];
      while (i < lines.length && lines[i].trim() && !/^(#|\s*\||\s*[-*]\s)/.test(lines[i])) {
        para.push(lines[i].trim());
        i += 1;
      }
      blocks.push({ t: 'p', inl: inline(para.join(' ')) });
    }
  }
  return blocks;
}

// ---------- source view highlighting ----------

export type Span = { cls?: 'hk' | 'hs' | 'hc' | 'hh'; text: string };

function splitBy(text: string, re: RegExp, cls: Span['cls']): Span[] {
  const out: Span[] = [];
  let last = 0;
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > last) out.push({ text: text.slice(last, i) });
    out.push({ cls, text: m[0] });
    last = i + m[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}

function refine(spans: Span[], re: RegExp, cls: Span['cls']): Span[] {
  return spans.flatMap((s) => (s.cls ? [s] : splitBy(s.text, re, cls)));
}

const PY_KEYWORDS = /\b(from|import|def|return|class|if|elif|else|for|while|in|not|and|or|is|with|as|try|except|finally|raise|lambda|yield|pass|None|True|False|round|sum|len|min|max)\b/g;

function highlightPython(line: string): Span[] {
  let spans = splitBy(line, /("""[^"]*"""|"""[^"]*$|"[^"\n]*"|'[^'\n]*')/g, 'hs');
  spans = refine(spans, /#.*$/g, 'hc');
  return refine(spans, PY_KEYWORDS, 'hk');
}

function highlightMarkdown(line: string, inFrontMatter: boolean): Span[] {
  if (/^#+ /.test(line)) return [{ cls: 'hh', text: line }];
  if (line === '---') return [{ cls: 'hc', text: line }];
  let spans: Span[] = [{ text: line }];
  if (inFrontMatter) spans = refine(spans, /^[A-Za-z_][\w-]*:/g, 'hc');
  return refine(spans, /\[\[[^\]]+\]\]/g, 'hk');
}

function highlightData(line: string, lang: 'json' | 'yaml'): Span[] {
  if (lang === 'yaml') return refine(refine([{ text: line }], /#.*$/g, 'hc'), /^\s*[\w-]+:/g, 'hk');
  return splitBy(line, /"(?:[^"\\]|\\.)*"/g, 'hs');
}

export type Lang = 'md' | 'py' | 'json' | 'yaml' | 'text';

export function langOf(path: string): Lang {
  if (/\.py$/i.test(path)) return 'py';
  if (/\.json$/i.test(path)) return 'json';
  if (/\.ya?ml$/i.test(path)) return 'yaml';
  if (/\.(md|markdown)$/i.test(path)) return 'md';
  return 'text';
}

export function highlight(src: string, lang: Lang): Span[][] {
  const lines = src.replace(/\r\n/g, '\n').split('\n');
  let fm = lang === 'md' && lines[0] === '---';
  return lines.map((line, i) => {
    if (lang === 'py') return highlightPython(line);
    if (lang === 'json' || lang === 'yaml') return highlightData(line, lang);
    if (lang !== 'md') return [{ text: line }];
    const spans = highlightMarkdown(line, fm && i > 0);
    if (fm && i > 0 && line === '---') fm = false;
    return spans;
  });
}
