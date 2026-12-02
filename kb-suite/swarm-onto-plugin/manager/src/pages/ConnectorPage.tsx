// 扩展 › 连接器广场 › 新建数据源 (ontology-data/v1 §3): type, connection form
// built from the type's field list, AI filling from a pasted description, test,
// save; saved from a package, it starts binding (auto-mapping) and links back.

import { useEffect, useRef, useState } from 'react';
import type { AutofillLog, Connector, ConnectorField, ConnectorTest, ConnectorType } from '../api/types.ts';
import { openPackage } from '../host.ts';
import { fileKind, firstChar } from '../logic/format.ts';
import type { ConnectorRoute } from '../logic/route.ts';
import { Fi, Kt, Spin, Tap, TBtn, inStyle, toast } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { invalidate, useApi, useLoad } from '../ui/load.ts';

const MAX_ATTACHMENT = 200 * 1024;
const SUB: Record<string, string> = { relational: '关系库', graph: '图数据库' };

type Bind = { jobId: string; finished: boolean; objects?: number };

export function ConnectorPage({ route }: { route: ConnectorRoute }) {
  const api = useApi();
  const types = useLoad('connector-types', () => api.connectorTypes());
  const conns = useLoad('connectors', () => api.connectors());
  const pkg = useLoad(route.pkg ? `pkg:${route.pkg}` : null, () => api.package(route.pkg as string));
  const existing = route.id ? conns.data?.find((c) => c.id === route.id) ?? null : null;

  const [type, setType] = useState<string | null>(route.type);
  const [name, setName] = useState<string>(route.name ?? '');
  const [editingName, setEditingName] = useState(false);
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [aiKeys, setAiKeys] = useState<Set<string>>(new Set());
  const [password, setPassword] = useState('');
  const [text, setText] = useState('');
  const [attachment, setAttachment] = useState<{ name: string; content: string } | null>(null);
  const [logs, setLogs] = useState<AutofillLog[]>([]);
  const [aiBusy, setAiBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [tested, setTested] = useState<ConnectorTest | null>(null);
  const [saved, setSaved] = useState<Connector | null>(null);
  const [bind, setBind] = useState<Bind | null>(null);
  const timers = useRef<number[]>([]);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => () => timers.current.forEach((t) => window.clearTimeout(t)), []);
  // an existing connector: start from its saved values
  useEffect(() => {
    if (!existing) return;
    setType(existing.type);
    setName(existing.name);
    setValues({ ...(existing.config ?? {}) });
  }, [existing]);

  const typeList = types.data ?? [];
  const current: ConnectorType | undefined = typeList.find((t) => t.type === type) ?? typeList[0];
  const fields = current?.fields ?? [];
  const later = (ms: number, fn: () => void) => timers.current.push(window.setTimeout(fn, ms));

  const startAi = async () => {
    if (aiBusy || (!text.trim() && !attachment)) {
      if (!text.trim() && !attachment) toast('先粘贴连接说明或加附件');
      return;
    }
    setAiBusy(true);
    setLogs([]);
    try {
      const r = await api.autofill({ type: type ?? undefined, text, attachment: attachment ?? undefined });
      setType(r.type);
      const t = typeList.find((x) => x.type === r.type);
      const fill = (t?.fields ?? []).filter((f) => !f.secret && r.config[f.key] !== undefined);
      // the design's pacing: log lines every 0.7 s, fields every 0.45 s
      r.log.forEach((l, i) => later((0.6 + i * 0.7) * 1000, () => setLogs((ls) => [...ls, l])));
      fill.forEach((f, i) => later((1.2 + i * 0.45) * 1000, () => {
        setValues((v) => ({ ...v, [f.key]: r.config[f.key] }));
        setAiKeys((k) => new Set([...k, f.key]));
      }));
      later(Math.max(r.log.length * 0.7, 1.2 + fill.length * 0.45) * 1000, () => setAiBusy(false));
    } catch (e) {
      toast((e as Error).message, true);
      setAiBusy(false);
    }
  };

  const config = () => {
    const out: Record<string, unknown> = {};
    for (const f of fields) if (!f.secret && values[f.key] !== undefined && values[f.key] !== '') out[f.key] = values[f.key];
    return out;
  };

  const test = async () => {
    if (!current || testing) return;
    setTesting(true);
    setTested(null);
    try {
      const r = await api.testConnector({ type: current.type, config: config(), secrets: password ? { password } : undefined, connector_id: existing?.id ?? saved?.id });
      setTested(r);
      if (r.ok) setLogs((ls) => [...ls, { status: 'ok', text: '测试连接通过' }]);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    if (!current) return;
    const title = name.trim() || current.label;
    if (!existing && !tested?.ok) {
      toast('先测试连接，通过后再保存');
      return;
    }
    try {
      const c = existing
        ? await api.updateConnector(existing.id, { name: title, config: config(), secrets: password ? { password } : undefined })
        : await api.createConnector({ name: title, type: current.type, config: config(), secrets: { password } });
      setSaved(c);
      toast(`已保存连接器「${title}」`);
      invalidate('connectors');
      // saved from a package: binding = AI auto-mapping with this connector
      if (route.pkg && route.ver && !existing) {
        const r = await api.autoMap(route.pkg, route.ver, { connector_id: c.id });
        setBind({ jobId: r.job_id, finished: false });
      }
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  // follow the binding job so "用到它的本体包" can say how much it mapped
  useEffect(() => {
    if (!bind || bind.finished) return undefined;
    return api.jobEvents(bind.jobId, {
      event: (_s, event) => {
        if (event === 'finished') {
          setBind((b) => (b ? { ...b, finished: true } : b));
          invalidate('connectors');
        }
      },
    });
  }, [api, bind?.jobId]);

  const back = () => {
    if (!route.pkg || !saved) return;
    openPackage({ pid: route.pkg, ver: route.ver, tab: 'ds', sel: saved.id, job: bind?.jobId ?? null });
  };

  const attach = async (f: File | undefined) => {
    if (!f) return;
    if (f.size > MAX_ATTACHMENT) {
      toast('附件不能超过 200 KB', true);
      return;
    }
    setAttachment({ name: f.name, content: await f.text() });
  };

  const setValue = (f: ConnectorField, v: unknown) => {
    setValues((x) => ({ ...x, [f.key]: v }));
    setAiKeys((k) => {
      const n = new Set(k);
      n.delete(f.key);
      return n;
    });
    setTested(null);
  };

  const pkgName = pkg.data?.name;
  const savedConn = saved ? conns.data?.find((c) => c.id === saved.id) ?? saved : existing;
  const used = savedConn?.used_by ?? [];
  const pendingPkg = route.pkg && !used.some((u) => u.package_id === route.pkg) ? route.pkg : null;
  const plain = fields.filter((f) => !f.secret && f.input !== 'switch');
  const secret = fields.filter((f) => f.secret);
  const switches = fields.filter((f) => !f.secret && f.input === 'switch');
  const title = name || (existing ? existing.name : current ? `新建${current.label}数据源` : '新建数据源');

  return (
    <main className="cpage" id="cmain">
      <div className="crumb">扩展<Icon name="right" />连接器广场<Icon name="right" />{existing ? existing.name : '新建数据源'}</div>
      <div className="cttl">
        {editingName ? (
          <input className="nm" autoFocus value={name} placeholder="数据源名称" onChange={(e) => setName(e.target.value)} onBlur={() => setEditingName(false)} onKeyDown={(e) => e.key === 'Enter' && setEditingName(false)} />
        ) : (
          <h1 role="button" tabIndex={0} title="改名" onClick={() => setEditingName(true)}>{title}</h1>
        )}
        <span className="chip">数据源</span>
      </div>
      <div className="cgrid">
        <div className="cform">
          <div className="clbl">类型</div>
          <div className="ctypes" id="ctypes">
            {typeList.map((t) => (
              <Tap key={t.type} className={`ctype${current?.type === t.type ? ' on' : ''}`} k={`ctype:${t.type}`} onClick={() => !existing && (setType(t.type), setTested(null))}>
                <span className="ic"><Icon name={t.kind === 'graph' ? 'graph' : 'db'} /></span>
                <div>{t.label}<i>{SUB[t.kind] ?? t.kind}</i></div>
              </Tap>
            ))}
          </div>
          <div className="clbl" style={{ marginTop: 22 }}>连接</div>
          <div id="cfields">
            {plain.map((f) => {
              const ai = aiKeys.has(f.key);
              return (
                <div className="frow" key={f.key}>
                  <label htmlFor={`f-${f.key}`}>{f.label}</label>
                  <div className={`inp${ai ? ' ai' : ''}`}>
                    <input id={`f-${f.key}`} key={ai ? 'ai' : 'man'} style={ai ? inStyle(0, 0.25, 0) : undefined} inputMode={f.input === 'number' ? 'numeric' : undefined}
                      value={values[f.key] === undefined ? '' : String(values[f.key])}
                      onChange={(e) => setValue(f, f.input === 'number' && e.target.value ? Number(e.target.value) || e.target.value : e.target.value)} />
                    {ai && <span className="aib">AI</span>}
                  </div>
                </div>
              );
            })}
          </div>
          {secret.map((f) => (
            <div className="frow" key={f.key}>
              <label htmlFor="pw">{f.label}</label>
              <div className="inp need" id="pwbox">
                <input id="pw" className="pw" type="password" autoComplete="new-password" value={password} onChange={(e) => { setPassword(e.target.value); setTested(null); }} />
                <span className="hb2"><Icon name="lock" />只由你填写</span>
              </div>
            </div>
          ))}
          <div id="cro">
            {switches.map((f) => {
              const ai = aiKeys.has(f.key);
              const on = Boolean(values[f.key]);
              return (
                <div className="frow" key={f.key}>
                  <label>{f.label}</label>
                  <div className={`inp${ai ? ' ai' : ''}`}>
                    <Tap className={`tg${on ? ' on' : ''}`} style={{ transform: 'scale(.85)', transformOrigin: 'left center' }} onClick={() => setValue(f, !on)} />
                    <span className="sp" />{ai && <span className="aib">AI</span>}
                  </div>
                </div>
              );
            })}
          </div>
          <div className="cbtns" id="cbtns">
            <Tap className="btn sm" k="c-test" onClick={test}>{testing && <Spin />}测试连接</Tap>
            <Tap className="btn sm pri" k="c-save" onClick={save}>保存</Tap>
            {tested && (tested.ok
              ? <span className="tres" style={inStyle()}><Icon name="check" />{tested.summary ?? '连接成功'}{tested.elapsed_ms != null ? ` · ${tested.elapsed_ms} ms` : ''}</span>
              : <span className="tres bad" style={inStyle()}><Icon name="x" />{[tested.summary, ...(tested.checks ?? []).filter((c) => !c.ok).map((c) => c.detail)].filter(Boolean).join(' · ')}</span>)}
            {saved && route.pkg && pkgName && (
              <a className="tbtn" style={{ marginLeft: 8, ...inStyle(0.6) }} data-k="c-back" role="button" tabIndex={0} onClick={back}><Icon name="left" />回到{pkgName}</a>
            )}
          </div>
        </div>
        <div className="cai">
          <div className="ah"><Icon name="sparkle" />AI 自动配置</div>
          <div className="pin" id="aipin">
            <textarea id="aiin" rows={3} placeholder="粘贴连接说明、连接串或文档" value={text} onChange={(e) => setText(e.target.value)} />
            {attachment && (
              <div><span className="cchip" style={{ height: 26 }}><Fi t={fileKind(attachment.name, 'md')} />{attachment.name}<span className="x" role="button" tabIndex={0} onClick={() => setAttachment(null)}><Icon name="x" /></span></span></div>
            )}
            <div className="acts">
              <TBtn icon="paper" k="ai-att" onClick={() => fileInput.current?.click()}>附件</TBtn>
              <input ref={fileInput} type="file" style={{ display: 'none' }} onChange={(e) => { void attach(e.target.files?.[0]); e.target.value = ''; }} />
              <Tap className="btn sm pri" k="ai-go" onClick={startAi}>{aiBusy ? <Spin /> : <Icon name="sparkle" style={{ width: 13, height: 13 }} />}开始配置</Tap>
            </div>
          </div>
          <div className="alog" id="ailog">
            {logs.map((l, i) => {
              const lock = l.status === 'warn' && /密码|密钥/.test(l.text);
              return (
                <div className="l" key={`${i}${l.text}`} style={inStyle(0, 0.25, 4)}>
                  <span className={l.status === 'ok' ? 'ok' : 'wa'}><Icon name={l.status === 'ok' ? 'check' : lock ? 'lock' : 'cross'} /></span>
                  {l.text}{l.result && <span className="r">{l.result}</span>}
                </div>
              );
            })}
          </div>
          <div className="used" id="cused">
            用到它的本体包
            {used.map((u) => (
              <UsedRow key={u.package_id} name={u.name} meta={`已绑定 · AI 映射 ${u.objects_mapped ?? 0} 处`} />
            ))}
            {pendingPkg && pkgName && <UsedRow name={pkgName} meta={bind ? (bind.finished ? '已绑定' : '已绑定 · AI 映射中') : '待绑定'} />}
            {!used.length && !pendingPkg && <div className="rf" style={{ color: '#a1a1aa' }}>还没有</div>}
          </div>
        </div>
      </div>
    </main>
  );
}

function UsedRow({ name, meta }: { name: string; meta: string }) {
  return (
    <div className="rf">
      <Kt cls="b" ch={firstChar(name)} />
      <div className="tx"><b>{name}</b><i>{meta}</i></div>
      <span className="lk"><Icon name="right" /></span>
    </div>
  );
}
