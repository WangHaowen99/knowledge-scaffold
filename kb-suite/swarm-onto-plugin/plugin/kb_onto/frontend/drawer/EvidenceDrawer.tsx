// The evidence drawer (ontology-agent/v1 §6.4), drawn as in the design prototype (task.js drawerHtml): a query
// with its statement and returned rows, a calculation with input, output, run environment and script, or a page
// of the source document with the cited passage marked. One drawer for the page, on top of Swarm.
import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { FileBadge, Icon, Spin } from '../ui/icons';
import { enter, useNow } from '../ui/motion';
import { closeEvidence, loadEvidence, useDrawer } from '../cards/store';
import { whenTaskPageLeft } from '../hostAdapter';
import { baseName, compactJson, dirName, fileKind, highlight, millis, parsedJson, runLabel, seconds } from '../cards/format';
import type { CalcEvidence, Evidence, QueryEvidence, RuleEvidence, SourceEvidence } from '../cards/types';

const MAX_ROWS = 6;
const CONNECTOR_TYPES: Record<string, string> = {
  postgresql: 'PostgreSQL', mysql: 'MySQL', sqlserver: 'SQL Server', neo4j: 'Neo4j',
};

function Code({ source }: { source: string }) {
  return (
    <pre className="kbo-dcode">
      {highlight(source).map((token, i) => (token.kind ? <span key={i} className={`kbo-h${token.kind}`}>{token.text}</span> : token.text))}
    </pre>
  );
}

/** A note where **x** is bold, as the design's 「日均 18.6 m³/h」. */
function Note({ text }: { text?: string }) {
  if (!text) return null;
  return <div className="kbo-dnote">{text.split(/\*\*([^*]+)\*\*/).map((part, i) => (i % 2 ? <b key={i}>{part}</b> : part))}</div>;
}

function Head({ icon, title, meta }: { icon: ReactNode; title: string; meta: string }) {
  return (
    <div className="kbo-drh">
      {icon}
      <div><b>{title}</b><div className="kbo-dm">{meta}</div></div>
      <span className="kbo-sp" />
      <span className="kbo-ib" role="button" aria-label="关闭" onClick={closeEvidence}><Icon name="x" /></span>
    </div>
  );
}

function cell(value: unknown): string {
  if (value == null) return '';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function QueryBody({ ev }: { ev: QueryEvidence }) {
  const type = CONNECTOR_TYPES[ev.connector?.type || ''] || ev.connector?.type || '';
  const how = ev.generated_by === 'mapping' ? '按映射生成' : ev.generated_by || '';
  const account = ev.account === 'readonly' ? '只读账号' : ev.account || '';
  return (
    <>
      <Head icon={<span className="kbo-dic"><Icon name="db" /></span>} title={`查询 · ${ev.connector?.name || ''}`}
        meta={[type, how, account, millis(ev.elapsed_ms)].filter(Boolean).join(' · ')} />
      <div className="kbo-dbody">
        {(ev.queries || []).map((query, i) => {
          const columns = query.columns || [];
          const rows = (query.rows || []).slice(0, MAX_ROWS);
          const table = columns.length > 0 && (query.row_count ?? rows.length) > 1;
          return (
            <div key={i}>
              <div className="kbo-dsec">查询 {i + 1} · {query.title}</div>
              <Code source={query.statement || ''} />
              {table ? (
                <table className="kbo-smp">
                  <thead><tr>{columns.map((c) => <th key={c} className={c === query.highlight_column ? 'kbo-hit' : ''}>{c}</th>)}</tr></thead>
                  <tbody>
                    {rows.map((row, r) => (
                      <tr key={r}>{columns.map((c, k) => <td key={c} className={c === query.highlight_column ? 'kbo-hit' : ''}>{cell(row[k])}</td>)}</tr>
                    ))}
                  </tbody>
                </table>
              ) : null}
              <Note text={query.note} />
            </div>
          );
        })}
      </div>
    </>
  );
}

const FILES: Record<string, string> = {
  package_readonly: '只读本体包', read_only_package: '只读本体包', readonly: '只读', none: '不可访问', readwrite: '可读写', workspace: '工作区',
};

function sandboxRows(ev: CalcEvidence): Array<[string, string]> {
  const box = ev.sandbox;
  if (!box) return [];
  const network = box.network === true || box.network === 'on' ? '开启' : box.network === false || box.network === 'off' ? '关闭' : String(box.network ?? '');
  return [['网络', network], ['文件', FILES[box.files || ''] || box.files || ''], ['限时', box.timeout_s != null ? `${box.timeout_s} s` : '']];
}

/** The drawer's head for a calculation: onto-hub's own words, else the file and how it actually ran. */
export function calcTitle(ev: CalcEvidence): string {
  return ev.title || `${baseName(ev.script?.path)} · ${runLabel(ev.sandbox?.mode)}`;
}

function CalcBody({ ev }: { ev: CalcEvidence }) {
  const path = ev.script?.path;
  const meta = [ev.script?.package_version ? `本体包 v${ev.script.package_version}` : '', dirName(path), seconds(ev.elapsed_ms),
    ev.exit_code != null ? `退出码 ${ev.exit_code}` : ''].filter(Boolean).join(' · ');
  const local = Boolean(ev.sandbox?.mode) && ev.sandbox?.mode !== 'jiuwenbox';
  return (
    <>
      <Head icon={<FileBadge kind={fileKind(path) === 'md' ? 'py' : fileKind(path)} size="xl" />} title={calcTitle(ev)} meta={meta} />
      <div className="kbo-dbody">
        <div className="kbo-dsec">输入</div><Code source={compactJson(parsedJson(ev.input))} />
        <div className="kbo-dsec">输出</div><Code source={compactJson(parsedJson(ev.output))} />
        {ev.sandbox ? (
          <>
            <div className="kbo-dsec">运行环境</div>
            {sandboxRows(ev).map(([k, v]) => <div className="kbo-dkv" key={k}><span>{k}</span><b>{v}</b></div>)}
            {local ? <Note text={ev.sandbox.reason} /> : null}
          </>
        ) : null}
        <div className="kbo-dsec">脚本</div><Code source={ev.source || ''} />
      </div>
    </>
  );
}

/** The running head's parts, document first (a part onto-hub left empty is not shown). */
export function headerParts(header: SourceEvidence['header']): string[] {
  return [header?.title, header?.section].filter((part): part is string => typeof part === 'string' && part !== '');
}

function SourceBody({ ev }: { ev: SourceEvidence }) {
  const doc = ev.doc || {};
  const where = doc.page ? `第 ${doc.page} 页` : doc.locator || '';
  const meta = [doc.kb_name, (doc.folder || '').split('/').filter(Boolean).join(' / '), where].filter(Boolean).join(' · ');
  const header = headerParts(ev.header);
  return (
    <>
      <Head icon={<FileBadge kind={fileKind(doc.title)} size="xl" />} title={doc.title || ''} meta={meta} />
      <div className="kbo-pgw">
        <div className="kbo-pg kbo-big">
          <div className="kbo-hdr">{header.map((part, i) => <span key={i}>{part}</span>)}</div>
          {(ev.page_text || []).map((block, i) => {
            const cls = block.highlight ? 'kbo-mark' : undefined;
            if (block.kind === 'h3') return <h3 key={i} className={cls}>{block.text}</h3>;
            if (block.kind === 'h4') return <h4 key={i} className={cls}>{block.text}</h4>;
            return <p key={i} className={cls}>{block.text}</p>;
          })}
          {ev.footer ? <div className="kbo-ft">{ev.footer}</div> : null}
        </div>
      </div>
    </>
  );
}

function RuleBody({ ev }: { ev: RuleEvidence }) {
  return (
    <>
      <Head icon={<span className="kbo-dic"><Icon name="cube" /></span>} title={ev.title || ''}
        meta={[ev.version ? `本体包 v${ev.version}` : '', ev.path].filter(Boolean).join(' · ')} />
      <div className="kbo-dbody"><div className="kbo-dsec">规则</div><Note text={ev.summary} /></div>
    </>
  );
}

function Body({ ev }: { ev: Evidence }) {
  if (ev.kind === 'query') return <QueryBody ev={ev} />;
  if (ev.kind === 'calc') return <CalcBody ev={ev} />;
  if (ev.kind === 'source') return <SourceBody ev={ev} />;
  return <RuleBody ev={ev as RuleEvidence} />;
}

export function EvidenceDrawerView({ evidence, error, at, now }: { evidence: Evidence | null; error: string | null; at: number; now: number }) {
  const kind = evidence?.kind === 'query' || evidence?.kind === 'calc' ? ' kbo-dq2' : '';
  return (
    <div className={`kbo-root kbo-drawer${kind}`} style={enter(at, now, 0, 0.3, 10)} role="dialog" aria-label="证据">
      {evidence ? <Body ev={evidence} /> : (
        <>
          <Head icon={<span className="kbo-dic"><Icon name="db" /></span>} title={error ? '没能打开这条证据' : '正在读取'} meta={error || ''} />
          {error ? null : <div className="kbo-dwait"><Spin /></div>}
        </>
      )}
    </div>
  );
}

export function EvidenceDrawer() {
  const open = useDrawer();
  const [loaded, setLoaded] = useState<{ id: string; evidence: Evidence | null; error: string | null } | null>(null);
  const now = useNow(open ? open.at + 400 : 0);
  useEffect(() => {
    if (!open) return undefined;
    let current = true;
    setLoaded({ id: open.id, evidence: null, error: null });
    loadEvidence(open.id)
      .then((evidence) => current && setLoaded({ id: open.id, evidence, error: null }))
      .catch((err: unknown) => current && setLoaded({ id: open.id, evidence: null, error: err instanceof Error ? err.message : String(err) }));
    return () => {
      current = false;
    };
  }, [open?.id]);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeEvidence();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [Boolean(open)]);
  // the drawer belongs to the conversation: another page of the left-hand navigation closes it
  useEffect(() => (open ? whenTaskPageLeft(closeEvidence) : undefined), [Boolean(open)]);
  if (!open) return null;
  const view = loaded?.id === open.id ? loaded : { evidence: null, error: null };
  return createPortal(<EvidenceDrawerView evidence={view.evidence} error={view.error} at={open.at} now={now} />, document.body);
}

