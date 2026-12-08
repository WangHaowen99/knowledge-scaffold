import { ArrowUpRight, ChevronDown, ChevronRight, Crosshair, SlidersHorizontal } from 'lucide-react';
import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react';
import FileView, { canPreview } from './FileView';
import { RetrievalSection } from './KbConfigForm';
import Markdown from './Markdown';
import SchemaForm, { schemaDefaults } from './SchemaForm';
import { has, nativeConfig, offers, useKbScope, type JsonSchema } from './backend';
import { locate } from './evidence';
import { releaseFile } from './fileStore';
import { locatorText, typeTag } from './format';
import { canLocate, focusView, linesOf, previewKind, textWindow, type Focus } from './preview';
import { useConfigMeta } from './meta';
import { rpc } from './rpc';
import { fileTag, funnelOf, plainSnippet, queryTerms, scoreText, termRanges, traceNote, wikiMeta } from './searchView';
import { errorText, useToast } from './toast';
import type { DocumentItem, KnowledgeBase, RetrievalConfig, SearchHit, SearchTrace, WikiPage } from './types';
import { Badge, Button, Empty, Spinner, Switch } from './ui';

const MATCH_LABEL: Record<string, string> = {
  vector: '向量',
  keyword: '关键词',
  exact: '原样匹配',
  question: '问题',
  rerank: '重排',
  expansion: '查询扩展',
  merged: '已合并',
  expanded: '补上下文',
  parent: '父块',
  wiki: 'Wiki',
};

const L1_PREVIEW_CHARS = 60000;
const SNIPPET_MARKS = 30;
const PREVIEW_MARKS = 150;
const TERM_HIGHLIGHT = 'kb-search-term';
const DEFAULT_TOP_K = 8;
const TOP_K_CHOICES = [5, 8, 10, 20, 30];

/** on the panel itself; every other retrieval setting is under 更多参数 */
const PANEL_KEYS: (keyof RetrievalConfig)[] = ['rerank_enabled', 'query_expansion', 'vector_threshold', 'keyword_threshold', 'rerank_candidates'];

/** Where to open a hit in the directory: its place in the file and its chunk. */
export type TreePlace = { focus?: Focus; chunkId?: string };

const folderText = (path: string | null | undefined) => (path ?? '').split('/').filter(Boolean).join(' / ');
const lineText = (line: number | null | undefined) => (line != null ? `第 ${line} 行` : '');
const WIKI_LINK = /\[\[([^[\]|\n]+?)(?:\|([^[\]\n]+?))?\]\]/g;
const wikiPlain = (text: string) => text.replace(WIKI_LINK, (_, slug: string, label?: string) => label ?? slug);
const isWiki = (hit: SearchHit) => hit.chunk_type === 'wiki_page';

function Snippet({ hit, terms }: { hit: SearchHit; terms: readonly string[] }) {
  const { text, core } = useMemo(() => plainSnippet(hit.content, hit.core), [hit.content, hit.core]);
  const marks = useMemo(() => (core ? [] : termRanges(text, terms, SNIPPET_MARKS)), [core, text, terms]);
  if (core) {
    const [a, b] = core;
    return (
      <div className="chunk-content clamp-more">
        <span className="muted">{text.slice(0, a)}</span>
        <mark className="core">{text.slice(a, b)}</mark>
        <span className="muted">{text.slice(b)}</span>
      </div>
    );
  }
  if (!marks.length) return <div className="chunk-content clamp">{text}</div>;
  const parts: ReactNode[] = [];
  let at = 0;
  for (const [a, b] of marks) {
    parts.push(text.slice(at, a), <mark key={a} className="term">{text.slice(a, b)}</mark>);
    at = b;
  }
  parts.push(text.slice(at));
  return <div className="chunk-content clamp-more">{parts}</div>;
}

function Funnel({ trace, busy }: { trace: SearchTrace; busy: boolean }) {
  const { recall, steps } = funnelOf(trace);
  const stages = [
    ...(recall.length
      ? [
          <span key="recall" className="funnel-group">
            {recall.map((s) => (
              <span key={s.key}>
                {s.label} <b className="num">{s.count}</b>
              </span>
            ))}
          </span>,
        ]
      : []),
    ...steps.map((s) => (
      <span key={s.key} className={`funnel-step ${s.key === 'returned' ? 'funnel-last' : ''}`}>
        {s.label} <b className="num">{s.count}</b>
      </span>
    )),
  ];
  return (
    <div className={`funnel ${busy ? 'funnel-busy' : ''}`}>
      {stages.map((stage, i) => (
        <Fragment key={stage.key}>
          {i ? <ChevronRight size={14} className="funnel-to" aria-hidden /> : null}
          {stage}
        </Fragment>
      ))}
      <span className="funnel-meta">
        {traceNote(trace).map((part, i) => (
          <span key={part.key} title={part.title}>
            {i ? ' · ' : ''}
            {part.text}
          </span>
        ))}
      </span>
    </div>
  );
}

/**
 * Markdown brings the marked lines to the middle with scrollIntoView, which scrolls the page as well:
 * the page goes back to where it was (child effects run first), only the preview keeps its scroll.
 */
function useKeepPageScroll(box: RefObject<HTMLElement>, rendered: unknown) {
  const page = useRef<{ el: HTMLElement; top: number }[]>([]);
  useLayoutEffect(() => {
    const kept: { el: HTMLElement; top: number }[] = [];
    for (let el = box.current?.closest('.search-preview')?.parentElement ?? null; el; el = el.parentElement) kept.push({ el, top: el.scrollTop });
    page.current = kept;
  }, [box, rendered]);
  useEffect(() => {
    for (const { el, top } of page.current) el.scrollTop = top;
  }, [rendered]);
}

/**
 * The blocks to mark terms in: the marked lines and, when they are shorter than the hit's passage (a hit that tells
 * only its first line), the blocks after them up to its length; the whole text when nothing is marked.
 */
function termScopes(root: HTMLElement, passageChars: number): { scopes: Element[]; marked: boolean } {
  const all = [...root.querySelectorAll('.md-hit')];
  const marked = all.filter((el) => !all.some((other) => other !== el && other.contains(el)));
  if (!marked.length) return { scopes: [root], marked: false };
  let length = marked.reduce((n, el) => n + (el.textContent?.length ?? 0), 0);
  const scopes = [...marked];
  for (let el = marked[marked.length - 1].nextElementSibling; el && length < passageChars && scopes.length < 40; el = el.nextElementSibling) {
    scopes.push(el);
    length += el.textContent?.length ?? 0;
  }
  return { scopes, marked: true };
}

/**
 * Marks the query's terms in the rendered text: in the hit's passage when it is marked, else anywhere, and then
 * scrolls the preview to the first. A CSS highlight, so the nodes React renders stay as they are.
 */
function useTermMarks(box: RefObject<HTMLElement>, terms: readonly string[] | undefined, rendered: unknown, passageChars: number) {
  useEffect(() => {
    const root = box.current;
    if (!root || !terms?.length || typeof Highlight === 'undefined' || typeof CSS === 'undefined' || !CSS.highlights) return;
    const { scopes, marked } = termScopes(root, passageChars);
    const ranges: Range[] = [];
    for (const scope of scopes) {
      const nodes: Text[] = [];
      const starts: number[] = [];
      let text = '';
      const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        starts.push(text.length);
        nodes.push(node as Text);
        text += (node as Text).data;
      }
      let first = 0;
      for (const [a, b] of termRanges(text, terms, PREVIEW_MARKS - ranges.length)) {
        while (first + 1 < nodes.length && starts[first + 1] <= a) first += 1;
        let last = first;
        while (last + 1 < nodes.length && starts[last + 1] < b) last += 1;
        const range = document.createRange();
        range.setStart(nodes[first], a - starts[first]);
        range.setEnd(nodes[last], b - starts[last]);
        ranges.push(range);
      }
      if (ranges.length >= PREVIEW_MARKS) break;
    }
    if (!ranges.length) return;
    const mark = new Highlight(...ranges);
    CSS.highlights.set(TERM_HIGHLIGHT, mark);
    const body = root.closest<HTMLElement>('.search-preview-body');
    if (!marked && body) {
      const at = ranges[0].getBoundingClientRect();
      const view = body.getBoundingClientRect();
      body.scrollTop += at.top - view.top - view.height / 3;
    }
    return () => {
      if (CSS.highlights.get(TERM_HIGHLIGHT) === mark) CSS.highlights.delete(TERM_HIGHLIGHT);
    };
  }, [box, terms, rendered, passageChars]);
}

/** The text of the document around the hit, the hit's lines (or passage) marked. */
function PassageText({ docId, focus, terms }: { docId: string; focus: Focus; terms?: readonly string[] }) {
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    setContent(null);
    setError(null);
    rpc
      .call<string>('docs.content', { doc_id: docId, level: 'L1' })
      .then((text) => alive && setContent(text))
      .catch((err) => alive && setError(errorText(err)));
    return () => {
      alive = false;
    };
  }, [docId]);
  const shown = useMemo(() => {
    if (content === null) return null;
    const range =
      focus.lineStart !== undefined ? { from: focus.lineStart, to: focus.lineEnd ?? focus.lineStart } : focus.text ? linesOf(content, focus.text) : null;
    const part = textWindow(content, L1_PREVIEW_CHARS, range?.from);
    const shift = part.firstLine - 1;
    return { text: part.text, highlight: range ? { from: range.from - shift, to: range.to - shift } : null };
  }, [content, focus]);
  const box = useRef<HTMLDivElement>(null);
  useKeepPageScroll(box, shown);
  useTermMarks(box, terms, shown, focus.text?.length ?? 0);
  if (error) return <div className="error-box">{error}</div>;
  if (!shown) {
    return (
      <div className="empty">
        <Spinner size={18} />
      </div>
    );
  }
  return (
    <div ref={box}>
      <Markdown text={shown.text} highlight={shown.highlight} />
    </div>
  );
}

/**
 * A hit's document, read-only. A located hit shows as 定位 does: the original at the hit where the page can show it
 * there, else the text around it; a hit without a place opens on the original when it can be shown.
 */
function HitPreview({
  kb,
  hit,
  focus,
  located,
  terms,
  onOpenInTree,
}: {
  kb: KnowledgeBase;
  hit: SearchHit;
  /** undefined while the hit is being located */
  focus?: Focus;
  /** whether evidence or the hit itself told where it is */
  located: boolean;
  /** the query's terms to mark in the text, for a hit that does not say which part matched */
  terms?: readonly string[];
  onOpenInTree: (doc: DocumentItem, place?: TreePlace) => void;
}) {
  const notify = useToast();
  const [doc, setDoc] = useState<DocumentItem | null>(null);
  useEffect(() => {
    let alive = true;
    setDoc(null);
    rpc
      .call<DocumentItem>('docs.get', { doc_id: hit.doc_id })
      .then((d) => alive && setDoc(d))
      .catch((err) => alive && notify(errorText(err), true));
    return () => {
      alive = false;
      releaseFile(hit.doc_id);
    };
  }, [hit.doc_id, notify]);

  const tag = doc ? typeTag(doc) : fileTag(hit.file_name);
  const page = locatorText(hit.locators) || (focus?.page ? `第 ${focus.page} 页` : '');
  const path = [folderText(doc ? doc.folder_path : hit.folder_path), hit.context_header, page || lineText(hit.line_start ?? focus?.lineStart)]
    .filter(Boolean)
    .join(' · ');
  const showsFile = Boolean(doc && has(kb, 'documents.file') && canPreview(doc));
  const view = !doc || !focus ? null : located ? focusView(focus, previewKind(doc.file_type), showsFile) : showsFile ? 'file' : 'content';

  return (
    <section className="doc-card search-preview" aria-label="命中预览">
      <div className="search-preview-head">
        {tag ? <span className={`type-tile type-${tag.toLowerCase()}`}>{tag}</span> : null}
        <div className="search-preview-title">
          <div className="search-preview-name" title={doc?.title ?? hit.title}>
            {doc?.title ?? hit.title}
          </div>
          {path ? (
            <div className="search-preview-path" title={path}>
              {path}
            </div>
          ) : null}
        </div>
        <Button size="sm" icon={<ArrowUpRight size={14} />} disabled={!doc} onClick={() => doc && onOpenInTree(doc, { focus, chunkId: hit.chunk_id })}>
          在目录中打开
        </Button>
      </div>
      <div className="drawer-body search-preview-body">
        {!doc || !focus ? (
          <div className="empty">
            <Spinner size={18} />
          </div>
        ) : view === 'file' ? (
          <FileView doc={doc} ranged={offers(kb, 'documents.file.range')} focus={focus} />
        ) : doc.parse_status !== 'completed' ? (
          <Empty title="文档还没有处理完成" />
        ) : (
          <PassageText docId={doc.id} focus={focus} terms={terms} />
        )}
      </div>
    </section>
  );
}

/** A Wiki hit's page, read-only, the hit's passage marked where it is found in the page. */
function WikiPreview({
  kbId,
  hit,
  terms,
  onOpenWiki,
}: {
  kbId: string;
  hit: SearchHit;
  terms?: readonly string[];
  onOpenWiki?: (slug: string) => void;
}) {
  const slug = hit.wiki_slug ?? '';
  const [page, setPage] = useState<WikiPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!slug) return;
    let alive = true;
    rpc
      .call<WikiPage>('wiki.page', { kb_id: kbId, slug })
      .then((p) => alive && setPage(p))
      .catch((err) => alive && setError(errorText(err)));
    return () => {
      alive = false;
    };
  }, [kbId, slug]);
  const shown = useMemo(() => {
    const text = wikiPlain(page ? page.content : slug ? '' : hit.content);
    if (!text) return null;
    const passage = wikiPlain(hit.core ? hit.content.slice(hit.core[0], hit.core[1]) : hit.content);
    return { text, highlight: linesOf(text, passage), passage };
  }, [page, slug, hit.content, hit.core]);
  const box = useRef<HTMLDivElement>(null);
  useKeepPageScroll(box, shown);
  useTermMarks(box, terms, shown, shown?.passage.length ?? 0);
  const meta = wikiMeta(page?.page_type ?? hit.wiki_type, page ? page.source_doc_ids.length : hit.wiki_sources?.length ?? 0);
  const title = page?.title ?? hit.title;

  return (
    <section className="doc-card search-preview" aria-label="命中预览">
      <div className="search-preview-head">
        <span className="type-tile type-wiki">W</span>
        <div className="search-preview-title">
          <div className="search-preview-name" title={title}>
            {title}
          </div>
          <div className="search-preview-path" title={meta}>
            {meta}
          </div>
        </div>
        <Button size="sm" icon={<ArrowUpRight size={14} />} disabled={!onOpenWiki || !slug} onClick={() => onOpenWiki?.(slug)}>
          在 Wiki 中打开
        </Button>
      </div>
      <div className="drawer-body search-preview-body">
        {error ? (
          <div className="error-box">{error}</div>
        ) : !shown ? (
          <div className="empty">
            <Spinner size={18} />
          </div>
        ) : (
          <div ref={box}>
            <Markdown text={shown.text} highlight={shown.highlight} />
          </div>
        )}
      </div>
    </section>
  );
}

type OptionValues = Record<string, unknown>;

/**
 * The search options another backend declares (contract 9.5), laid out like kb-service's panel: switches
 * first, then sliders for bounded numbers, choices as segments and groups of switches as chips. A
 * property's description is its tooltip; changed ones are marked.
 */
function OptionGrid({
  schema,
  value,
  defaults,
  onChange,
  wiki,
}: {
  schema: JsonSchema;
  value: OptionValues;
  defaults: OptionValues;
  onChange: (next: OptionValues) => void;
  /** the 包含 Wiki 页面 switch, when this knowledge base has Wiki pages to search */
  wiki?: { on: boolean; changed: boolean; set: (on: boolean) => void };
}) {
  const entries = Object.entries(schema.properties ?? {});
  const changed = (key: string) => JSON.stringify(value[key]) !== JSON.stringify(defaults[key]);
  const set = (key: string, v: unknown) => onChange({ ...value, [key]: v });
  const kind = (prop: JsonSchema) => {
    const type = Array.isArray(prop.type) ? prop.type.find((t) => t !== 'null') : prop.type;
    if (type === 'boolean') return 'switch';
    if ((type === 'number' || type === 'integer') && prop.minimum !== undefined && prop.maximum !== undefined) return 'slider';
    if (prop.enum?.length) return 'choice';
    if (type === 'object' && Object.values(prop.properties ?? {}).every((p) => p.type === 'boolean')) return 'chips';
    return 'other';
  };
  const switches = entries.filter(([, prop]) => kind(prop) === 'switch');
  const rest = entries.filter(([, prop]) => kind(prop) !== 'switch');
  const mark = (on: boolean) => (on ? 'param-changed' : undefined);
  return (
    <div className="param-grid">
      {wiki ? (
        <div className={mark(wiki.changed)}>
          <Switch checked={wiki.on} onChange={wiki.set} label="包含 Wiki 页面" />
        </div>
      ) : null}
      {switches.map(([key, prop]) => (
        <div key={key} className={mark(changed(key))} title={prop.description}>
          <Switch checked={Boolean(value[key])} onChange={(v) => set(key, v)} label={prop.title ?? key} />
        </div>
      ))}
      {rest.map(([key, prop]) => {
        const k = kind(prop);
        if (k === 'slider') {
          const min = prop.minimum as number;
          const max = prop.maximum as number;
          const fine = max - min <= 1;
          return (
            <div key={key} title={prop.description}>
              <ParamSlider
                label={prop.title ?? key}
                value={Number(value[key] ?? prop.default ?? min)}
                min={min}
                max={max}
                step={fine ? 0.05 : 1}
                digits={fine ? 2 : 0}
                changed={changed(key)}
                onChange={(v) => set(key, v)}
              />
            </div>
          );
        }
        if (k === 'choice') {
          const labels = prop['x-enum-labels'] ?? {};
          return (
            <div key={key} className={`param-choice ${changed(key) ? 'param-changed' : ''}`} title={prop.description}>
              <span className="field-label">{prop.title ?? key}</span>
              <div className="seg" role="radiogroup" aria-label={prop.title ?? key}>
                {(prop.enum ?? []).map((opt) => (
                  <button
                    key={String(opt)}
                    type="button"
                    role="radio"
                    aria-checked={value[key] === opt}
                    className={`seg-item ${value[key] === opt ? 'seg-item-on' : ''}`}
                    onClick={() => set(key, opt)}
                  >
                    {labels[String(opt)] ?? String(opt)}
                  </button>
                ))}
              </div>
            </div>
          );
        }
        if (k === 'chips') {
          const group = (value[key] ?? {}) as Record<string, boolean>;
          return (
            <div key={key} className={`param-choice ${changed(key) ? 'param-changed' : ''}`} title={prop.description}>
              <span className="field-label">{prop.title ?? key}</span>
              <div className="seg" role="group" aria-label={prop.title ?? key}>
                {Object.entries(prop.properties ?? {}).map(([sub, subProp]) => (
                  <button
                    key={sub}
                    type="button"
                    aria-pressed={Boolean(group[sub])}
                    className={`seg-item ${group[sub] ? 'seg-item-on' : ''}`}
                    onClick={() => set(key, { ...group, [sub]: !group[sub] })}
                  >
                    {subProp.title ?? sub}
                  </button>
                ))}
              </div>
            </div>
          );
        }
        return (
          <div key={key} className={mark(changed(key))}>
            <SchemaForm schema={{ type: 'object', properties: { [key]: prop } }} value={{ [key]: value[key] }} onChange={(v) => set(key, v[key])} />
          </div>
        );
      })}
    </div>
  );
}

function ParamSlider({
  label,
  value,
  min,
  max,
  step,
  digits,
  disabled,
  changed,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  digits: number;
  disabled?: boolean;
  changed?: boolean;
  onChange: (value: number) => void;
}) {
  const v = Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : min;
  const fill = { '--fill': (v - min) / (max - min) } as CSSProperties;
  return (
    <label className={`param-slider ${changed ? 'param-changed' : ''}`}>
      <span className="param-slider-head">
        <span className="field-label">{label}</span>
        <span className="num">{v.toFixed(digits)}</span>
      </span>
      <input type="range" min={min} max={max} step={step} value={v} disabled={disabled} style={fill} onChange={(e) => onChange(Number(e.target.value))} />
    </label>
  );
}

/** Results of the page's 检索测试 box: the same search the agent calls, with the recall funnel and each hit's scores. */
export default function SearchTab({
  kb,
  query,
  onOpenInTree,
  onOpenWiki,
  onHits,
}: {
  kb: KnowledgeBase;
  query: string;
  onOpenInTree: (doc: DocumentItem, place?: TreePlace) => void;
  /** a Wiki hit's page, opened in the Wiki tab */
  onOpenWiki?: (slug: string) => void;
  /** the hits of each search, for the directory tree to mark the folders they are in */
  onHits?: (hits: SearchHit[] | null) => void;
}) {
  const notify = useToast();
  const meta = useConfigMeta(nativeConfig(kb) ? kb.backend?.id ?? '' : null);
  const [topK, setTopK] = useState(DEFAULT_TOP_K);
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [searched, setSearched] = useState('');
  const [trace, setTrace] = useState<SearchTrace | null>(null);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{ hit: SearchHit; focus?: Focus; located?: boolean } | null>(null);
  const [showParams, setShowParams] = useState(false);
  const [showMore, setShowMore] = useState(false);
  const [overrides, setOverrides] = useState<Partial<RetrievalConfig>>({});
  const [includeWiki, setIncludeWiki] = useState(true);
  const native = nativeConfig(kb);
  const baseRetrieval = native ? kb.config.retrieval : undefined;
  const params = useMemo(() => ({ ...baseRetrieval, ...overrides }) as RetrievalConfig, [baseRetrieval, overrides]);
  const nativeChanged = Object.keys(overrides).filter(
    (k) => overrides[k as keyof RetrievalConfig] !== baseRetrieval?.[k as keyof RetrievalConfig],
  ) as (keyof RetrievalConfig)[];
  // kb-service without a rerank model: its rerank settings would change nothing
  const noRerank = native && meta !== null && !meta.models.rerank;
  const shownParams = noRerank ? { ...params, rerank_enabled: false } : params;
  const setParams = (v: Partial<RetrievalConfig>) =>
    setOverrides((cur) => {
      const next = { ...cur, ...v };
      if (noRerank) delete next.rerank_enabled;
      return next;
    });
  const changedSet = new Set(nativeChanged);
  const moreChanged = nativeChanged.filter((k) => !PANEL_KEYS.includes(k)).length;
  // another backend may declare what its search accepts in ``options`` (contract 9.5)
  const backend = useKbScope()?.backend;
  const optionsSchema = !native && offers(kb, 'search.options') ? backend?.search_options_schema ?? null : null;
  const optionDefaults = useMemo(() => schemaDefaults(optionsSchema), [optionsSchema]);
  const [optionEdits, setOptionEdits] = useState<Record<string, unknown> | null>(null);
  const optionValues = optionEdits ?? optionDefaults;
  const optionChanged = Object.keys(optionValues).filter(
    (k) => optionValues[k] !== undefined && JSON.stringify(optionValues[k]) !== JSON.stringify(optionDefaults[k]),
  );
  const changed = optionsSchema ? optionChanged : nativeChanged;
  const options = optionsSchema
    ? Object.fromEntries(optionChanged.map((k) => [k, optionValues[k]]))
    : Object.fromEntries(nativeChanged.map((k) => [k, overrides[k]]));
  const wikiSwitch = has(kb, 'wiki.read') && (!native || kb.config.wiki.enabled);
  const wikiChanged = wikiSwitch && !includeWiki;
  const changedCount = changed.length + (wikiChanged ? 1 : 0);
  const terms = useMemo(() => queryTerms(searched), [searched]);

  const resetParams = () => {
    if (optionsSchema) setOptionEdits(null);
    else setOverrides({});
    setIncludeWiki(true);
  };

  const hitsOut = useRef(onHits);
  hitsOut.current = onHits;
  useEffect(() => () => hitsOut.current?.(null), []);

  // every search sends the parameters shown at that moment
  const request = useRef({ topK, includeWiki, options: undefined as Record<string, unknown> | undefined });
  request.current = { topK, includeWiki, options: changed.length ? options : undefined };

  const withEvidence = offers(kb, 'evidence');
  // the hit's place, via the backend's evidence when it has it; its own text when nothing more is known
  const pick = useCallback(
    async (hit: SearchHit) => {
      if (isWiki(hit)) {
        setPreview({ hit });
        return;
      }
      // another hit of the same document keeps showing the last place until its own is known
      setPreview((cur) => (cur && !isWiki(cur.hit) && cur.hit.doc_id === hit.doc_id ? { ...cur, hit } : { hit }));
      const place = await locate(hit.anchor_id, { locators: hit.locators, line_start: hit.line_start }, withEvidence);
      const passage = hit.core ? hit.content.slice(hit.core[0], hit.core[1]) : hit.content;
      setPreview((cur) => (cur?.hit === hit ? { hit, focus: { text: passage, ...place }, located: Object.keys(place).length > 0 } : cur));
    },
    [withEvidence],
  );

  const searchSeq = useRef(0);
  const run = useCallback(async () => {
    if (!query.trim()) return;
    const seq = ++searchSeq.current;
    const { topK: top, includeWiki: wiki, options: opts } = request.current;
    setBusy(true);
    try {
      const res = await rpc.call<{ items: SearchHit[]; trace?: SearchTrace }>('search', {
        query: query.trim(),
        kb_ids: [kb.id],
        top_k: top,
        include_wiki: wiki,
        options: opts,
        trace: true,
      });
      if (seq !== searchSeq.current) return;
      setHits(res.items);
      setSearched(query.trim());
      setTrace(res.trace ?? null);
      hitsOut.current?.(res.items);
      if (res.items.length) void pick(res.items[0]);
      else setPreview(null);
    } catch (err) {
      if (seq === searchSeq.current) notify(errorText(err), true);
    } finally {
      if (seq === searchSeq.current) setBusy(false);
    }
  }, [query, kb.id, notify, pick]);

  // a new query or another 前 N 条 searches at once; the panel's edits wait for 重新检索
  useEffect(() => {
    void run();
  }, [run, topK]);

  const mark = (on: boolean) => (on ? 'param-changed' : undefined);

  return (
    <div className="search-page">
      <div className="search-tools">
        {trace ? <Funnel trace={trace} busy={busy} /> : <span className="muted funnel">{busy ? '检索中…' : ''}</span>}
        <select className="select filter-select" value={topK} onChange={(e) => setTopK(Number(e.target.value))} aria-label="返回条数">
          {TOP_K_CHOICES.map((n) => (
            <option key={n} value={n}>
              前 {n} 条
            </option>
          ))}
        </select>
        <Button
          size="sm"
          className={showParams ? 'btn-pressed' : ''}
          aria-pressed={showParams}
          icon={<SlidersHorizontal size={13} />}
          onClick={() => setShowParams(!showParams)}
        >
          参数
        </Button>
      </div>

      {showParams ? (
        <div className="param-panel">
          <div className="param-panel-head">
            <span className="param-panel-title">检索参数</span>
            {changedCount ? <span className="param-changed-tag">已改 {changedCount} 项，只用于本页测试</span> : null}
            <span className="grow" />
            <Button size="sm" disabled={!changedCount} onClick={resetParams}>
              恢复知识库设置
            </Button>
            <Button size="sm" variant="primary" disabled={busy} onClick={() => void run()}>
              重新检索
            </Button>
          </div>
          {native ? (
            <div className="param-native">
              <div className="param-grid">
                {wikiSwitch ? (
                  <div className={mark(wikiChanged)}>
                    <Switch checked={includeWiki} onChange={setIncludeWiki} label="包含 Wiki 页面" />
                  </div>
                ) : (
                  <span />
                )}
                <div className={mark(changedSet.has('rerank_enabled'))}>
                  <Switch checked={shownParams.rerank_enabled} disabled={noRerank} onChange={(v) => setParams({ rerank_enabled: v })} label="重排" />
                </div>
                <div className={mark(changedSet.has('query_expansion'))}>
                  <Switch checked={shownParams.query_expansion} onChange={(v) => setParams({ query_expansion: v })} label="查询扩展" />
                </div>
                <ParamSlider
                  label="向量阈值"
                  value={shownParams.vector_threshold}
                  min={0}
                  max={1}
                  step={0.05}
                  digits={2}
                  disabled={!shownParams.vector_enabled}
                  changed={changedSet.has('vector_threshold')}
                  onChange={(v) => setParams({ vector_threshold: v })}
                />
                <ParamSlider
                  label="关键词阈值"
                  value={shownParams.keyword_threshold}
                  min={0}
                  max={1}
                  step={0.05}
                  digits={2}
                  disabled={!shownParams.keyword_enabled}
                  changed={changedSet.has('keyword_threshold')}
                  onChange={(v) => setParams({ keyword_threshold: v })}
                />
                <ParamSlider
                  label="重排候选数"
                  value={shownParams.rerank_candidates}
                  min={1}
                  max={200}
                  step={1}
                  digits={0}
                  disabled={!shownParams.rerank_enabled}
                  changed={changedSet.has('rerank_candidates')}
                  onChange={(v) => setParams({ rerank_candidates: v })}
                />
              </div>
              <button type="button" className="param-more-toggle" aria-expanded={showMore} onClick={() => setShowMore(!showMore)}>
                更多参数
                {moreChanged ? <span className="param-more-count num">{moreChanged}</span> : null}
                <ChevronDown size={14} />
              </button>
              {showMore ? (
                <div className="param-more">
                  <RetrievalSection
                    value={shownParams}
                    onChange={setParams}
                    rerankModel={meta?.models.rerank}
                    rerankUnavailable={noRerank}
                    hide={PANEL_KEYS}
                    changed={changedSet}
                  />
                </div>
              ) : null}
            </div>
          ) : (
            <OptionGrid
              schema={optionsSchema ?? { type: 'object', properties: {} }}
              value={optionValues}
              defaults={optionDefaults}
              onChange={setOptionEdits}
              wiki={wikiSwitch ? { on: includeWiki, changed: wikiChanged, set: setIncludeWiki } : undefined}
            />
          )}
        </div>
      ) : null}

      <div className={`search-split ${preview ? 'search-split-open' : ''}`}>
        <div className="hits">
          {busy ? (
            <div className="empty">
              <Spinner size={18} />
            </div>
          ) : hits === null ? null : hits.length === 0 ? (
            <Empty title="没有检索到相关内容" hint="可以在「参数」里调低阈值或打开查询扩展再试。" />
          ) : (
            hits.map((hit, index) => {
              const wiki = isWiki(hit);
              const tag = wiki ? '' : fileTag(hit.file_name);
              const sources = hit.wiki_sources?.length ?? 0;
              const where = wiki
                ? [hit.context_header, sources ? `整理自 ${sources} 篇文档` : '']
                : [
                    folderText(hit.folder_path),
                    hit.context_header,
                    locatorText(hit.locators),
                    lineText(hit.line_start),
                    hit.merged_chunk_ids?.length ? `合并了 ${hit.merged_chunk_ids.length} 个分块` : '',
                  ];
              const whereText = where.filter(Boolean).join(' · ');
              const locatable = !wiki && canLocate(hit.anchor_id, hit);
              return (
                <div
                  className={`hit ${wiki ? 'hit-wiki' : ''} ${preview?.hit.chunk_id === hit.chunk_id ? 'hit-active' : ''}`}
                  key={hit.chunk_id}
                  onClick={() => void pick(hit)}
                >
                  <div className="hit-rank num">{index + 1}</div>
                  <div className="hit-main">
                    <div className="hit-head">
                      {wiki ? <span className="type-tag type-wiki">W</span> : null}
                      {tag ? <span className={`type-tag type-${tag.toLowerCase()}`}>{tag}</span> : null}
                      <span className="hit-title">{hit.title}</span>
                      <span className="hit-score num" title="排序分">
                        {hit.score.toFixed(3)}
                      </span>
                    </div>
                    {whereText || locatable ? (
                      <div className="hit-where">
                        <span className="hit-where-text">{whereText}</span>
                        {locatable ? (
                          <button
                            className="link-btn hit-locate"
                            onClick={(e) => {
                              e.stopPropagation();
                              void pick(hit);
                            }}
                          >
                            <Crosshair size={12} /> 定位
                          </button>
                        ) : null}
                      </div>
                    ) : null}
                    {hit.matched_by?.length || hit.tags?.length || hit.scores ? (
                      <div className="hit-tags">
                        {(hit.matched_by ?? []).map((m) => (
                          <Badge key={m}>{MATCH_LABEL[m] ?? m}</Badge>
                        ))}
                        {(hit.tags ?? []).map((t) => (
                          <Badge key={`tag-${t}`}>{t}</Badge>
                        ))}
                        {hit.scores ? <span className="score-row">{scoreText(hit)}</span> : null}
                      </div>
                    ) : null}
                    {hit.matched_question ? (
                      <div className="hit-question">
                        <span className="q-mark">问</span>
                        命中问题：{hit.matched_question}
                      </div>
                    ) : null}
                    <Snippet hit={hit} terms={terms} />
                  </div>
                </div>
              );
            })
          )}
        </div>
        {preview ? (
          isWiki(preview.hit) ? (
            <WikiPreview
              key={`wiki:${preview.hit.wiki_slug ?? preview.hit.chunk_id}`}
              kbId={kb.id}
              hit={preview.hit}
              terms={preview.hit.core ? undefined : terms}
              onOpenWiki={onOpenWiki}
            />
          ) : (
            <HitPreview
              key={preview.hit.doc_id}
              kb={kb}
              hit={preview.hit}
              focus={preview.focus}
              located={Boolean(preview.located)}
              terms={preview.hit.core ? undefined : terms}
              onOpenInTree={onOpenInTree}
            />
          )
        ) : null}
      </div>
    </div>
  );
}
