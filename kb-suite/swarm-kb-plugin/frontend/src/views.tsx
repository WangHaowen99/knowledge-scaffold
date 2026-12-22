// Content a backend produces in a shape only it knows (derived views, job reports, action results):
// markdown is rendered as such, JSON through a generic renderer that honours the declared hint.
import { useEffect, useState } from 'react';
import ImageInfo, { type ImageInfoData } from './ImageInfo';
import Markdown from './Markdown';
import { useKbScope, type ViewDecl } from './backend';
import { isManagedBackend } from './permissions';
import { startPolling } from './polling';
import { rpc } from './rpc';
import { errorText } from './toast';
import { Empty, Spinner } from './ui';

type Obj = Record<string, unknown>;
type Renderer = ViewDecl['renderer'];

const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const isScalar = (v: unknown) => v === null || ['string', 'number', 'boolean'].includes(typeof v);

const TIME_KEYS = ['time', 'date', 'timestamp', 'at', 'start', 'time_start', 'started_at', 'created_at'];
const TITLE_KEYS = ['title', 'label', 'name', 'event', 'summary'];
const TEXT_KEYS = ['description', 'detail', 'details', 'content', 'text', 'message'];
const LIST_KEYS = ['items', 'events', 'rows', 'entries', 'data'];
const MAX_COLUMNS = 8;
const MAX_ROWS = 500;

/** The rows of a list-shaped value: the value itself, or the first list of objects inside it. */
function rowsOf(data: unknown): Obj[] | null {
  const ok = (v: unknown): v is Obj[] => Array.isArray(v) && v.length > 0 && v.every(isObj);
  if (ok(data)) return data;
  if (Array.isArray(data) && data.length === 0) return [];
  if (!isObj(data)) return null;
  for (const key of [...LIST_KEYS, ...Object.keys(data)]) if (ok(data[key])) return data[key] as Obj[];
  return null;
}

const pick = (row: Obj, keys: string[]) => keys.map((k) => row[k]).find((v) => v !== undefined && v !== null && v !== '');

function Scalar({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === '') return <span className="muted">—</span>;
  if (typeof value === 'boolean') return <>{value ? '是' : '否'}</>;
  if (isScalar(value)) return <>{String(value)}</>;
  const text = JSON.stringify(value);
  return <code title={text.length > 120 ? text : undefined}>{text.length > 120 ? `${text.slice(0, 120)}…` : text}</code>;
}

function Table({ rows }: { rows: Obj[] }) {
  if (!rows.length) return <Empty title="暂无内容" />;
  const columns = Array.from(new Set(rows.slice(0, 50).flatMap((r) => Object.keys(r)))).slice(0, MAX_COLUMNS);
  return (
    <div className="json-table">
      <table className="table table-static">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, MAX_ROWS).map((row, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c}>
                  <Scalar value={row[c]} />
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Timeline({ rows }: { rows: Obj[] }) {
  if (!rows.length) return <Empty title="暂无内容" />;
  return (
    <ol className="timeline">
      {rows.slice(0, MAX_ROWS).map((row, i) => {
        const title = pick(row, TITLE_KEYS);
        const text = pick(row, TEXT_KEYS);
        return (
          <li key={i} className="timeline-item">
            <div className="timeline-time">
              <Scalar value={pick(row, TIME_KEYS)} />
            </div>
            <div className="timeline-body">
              {title !== undefined ? <div className="timeline-title">{String(title)}</div> : null}
              {text !== undefined ? <div className="timeline-text">{isScalar(text) ? String(text) : JSON.stringify(text)}</div> : null}
              {title === undefined && text === undefined ? <Scalar value={row} /> : null}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function KeyValues({ obj, depth }: { obj: Obj; depth: number }) {
  const entries = Object.entries(obj);
  if (!entries.length) return <Empty title="暂无内容" />;
  return (
    <dl className="info-grid">
      {entries.map(([k, v]) => (
        <div key={k} style={{ display: 'contents' }}>
          <dt>{k}</dt>
          <dd>
            <Generic data={v} depth={depth + 1} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Generic({ data, depth }: { data: unknown; depth: number }) {
  if (isScalar(data) || data === undefined) return <Scalar value={data} />;
  if (depth >= 2) return <pre className="json-pre">{JSON.stringify(data, null, 2)}</pre>;
  if (Array.isArray(data)) {
    if (data.every(isScalar)) return <>{data.map(String).join('、') || <span className="muted">—</span>}</>;
    const rows = rowsOf(data);
    if (rows) return <Table rows={rows} />;
    return <pre className="json-pre">{JSON.stringify(data, null, 2)}</pre>;
  }
  return <KeyValues obj={data as Obj} depth={depth} />;
}

export function JsonView({ data, renderer }: { data: unknown; renderer?: Renderer }) {
  if (renderer === 'timeline' || renderer === 'table') {
    const rows = rowsOf(data);
    if (rows) return renderer === 'timeline' ? <Timeline rows={rows} /> : <Table rows={rows} />;
  }
  if (renderer === 'kv' && isObj(data)) return <KeyValues obj={data} depth={0} />;
  return <Generic data={data} depth={0} />;
}

/** A `text` view's body: `{"text", "label"?}` (contract 9.3). */
export function textOf(content: unknown): { text: string; label: string | null } | null {
  if (!isObj(content) || typeof content.text !== 'string' || !content.text) return null;
  return { text: content.text, label: typeof content.label === 'string' && content.label ? content.label : null };
}

/** Text shown as it is: line breaks and indentation kept, never read as Markdown. */
export function PlainText({ text }: { text: string }) {
  return <pre className="view-text">{text}</pre>;
}

/** Markdown text or a JSON value; nothing to show is an empty state, not an error. */
export function ContentView({ content, renderer }: { content: unknown; renderer?: Renderer }) {
  if (content === null || content === undefined || content === '') return <Empty title="暂无内容" />;
  if (typeof content === 'string') return <Markdown text={content} />;
  if (renderer === 'text') {
    const body = textOf(content);
    return body ? <PlainText text={body.text} /> : <Empty title="暂无内容" />;
  }
  if (renderer === 'image_info' && isObj(content)) return <ImageInfo data={content as ImageInfoData} />;
  return <JsonView data={content} renderer={renderer} />;
}

/** A declared view's content for one target, fetched while `enabled`; `undefined` until read, null when there is none. */
export function useViewContent(view: ViewDecl | undefined, docId: string, enabled: boolean): unknown | null | undefined {
  const [state, setState] = useState<{ key: string; content: unknown | null } | null>(null);
  const key = view ? `${docId}|${view.id}` : '';
  useEffect(() => {
    if (!view || !enabled || state?.key === key) return undefined;
    let alive = true;
    rpc
      .call<{ media_type: string | null; content: unknown }>('views.get', { doc_id: docId, view: view.id })
      .then((res) => alive && setState({ key, content: res.content ?? null }))
      // an extra view is a nicety: a failure shows as no view rather than an error
      .catch(() => alive && setState({ key, content: null }));
    return () => {
      alive = false;
    };
  }, [key, enabled]);
  return state?.key === key ? state.content : undefined;
}

/** A view shown inside another tab (contract 9.3, slot file): nothing at all until it has content. */
export function SlotView({ view, docId }: { view: ViewDecl; docId: string }) {
  const content = useViewContent(view, docId, true);
  if (content === undefined || content === null || content === '') return null;
  return (
    <div className="slot-view">
      <ContentView content={content} renderer={view.renderer} />
    </div>
  );
}

/**
 * A declared view of a knowledge base or a document, fetched when shown. `onLabel` hears the name a `text` view
 * gives itself for this target (null when it gives none).
 */
export function ViewPane({
  view,
  target,
  onLabel,
}: {
  view: ViewDecl;
  target: { kb_id: string } | { doc_id: string };
  onLabel?: (label: string | null) => void;
}) {
  const [state, setState] = useState<{ content: unknown } | { error: string } | null>(null);
  const key = 'doc_id' in target ? target.doc_id : target.kb_id;
  const kb = useKbScope()?.kb;
  const aggregate = rpc.enterprise && 'kb_id' in target && isManagedBackend(kb);
  useEffect(() => {
    let alive = true;
    setState(null);
    const load = () => rpc
      .call<{ media_type: string | null; content: unknown }>('views.get', { ...target, view: view.id })
      .then((res) => {
        if (!alive) return;
        setState({ content: res.content });
        if (view.renderer === 'text') onLabel?.(textOf(res.content)?.label ?? null);
      })
      .catch((err) => alive && setState({ error: errorText(err) }));
    // A newly restricted library may retain the same role but lose its aggregate views.
    const polling = aggregate ? startPolling(load, () => 15000) : null;
    if (!polling) void load();
    else window.addEventListener('focus', polling.refresh);
    return () => {
      alive = false;
      polling?.stop();
      if (polling) window.removeEventListener('focus', polling.refresh);
    };
    // target is a fresh object on every render; its id is what decides a reload
  }, [key, view.id, aggregate]);
  if (state === null) {
    return (
      <div className="empty">
        <Spinner size={18} />
      </div>
    );
  }
  if ('error' in state) return <div className="error-box">{state.error}</div>;
  return <ContentView content={state.content} renderer={view.renderer} />;
}
