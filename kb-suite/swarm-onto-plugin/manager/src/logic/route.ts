// Hash routes. They are also the deep links other parts of kb-suite use
// (the task page's "打开本体包", the connector page's "回到 <包名>"):
//   #/packages/<pid>?ver=1.3.0&tab=ds&sel=补水泵
//   #/connectors/new?type=neo4j&package=<pid>&ver=1.3.1&name=管网图谱
//   #/connectors/<connector id>

export type Tab = 'ov' | 'g' | 'f' | 'l' | 'ds' | 'set';
export const TABS: Tab[] = ['ov', 'g', 'f', 'l', 'ds', 'set'];
const TAB_ALIASES: Record<string, Tab> = {
  overview: 'ov', graph: 'g', files: 'f', lineage: 'l', datasource: 'ds', data: 'ds', settings: 'set',
};

export type PackageRoute = {
  page: 'package';
  pid: string | null;
  ver: string | null;
  tab: Tab;
  sel: string | null;
  job: string | null; // an auto-mapping job to follow on the data source tab
};

export type ConnectorRoute = {
  page: 'connector';
  id: string | null; // null = new
  type: string | null;
  pkg: string | null; // the package we came from ("回到 <包名>", binding)
  ver: string | null;
  name: string | null;
};

export type Route = PackageRoute | ConnectorRoute;

export function parseTab(v: string | null | undefined): Tab {
  if (!v) return 'ov';
  if ((TABS as string[]).includes(v)) return v as Tab;
  return TAB_ALIASES[v] ?? 'ov';
}

export function parseRoute(hash: string): Route {
  const raw = hash.replace(/^#/, '');
  const qi = raw.indexOf('?');
  const path = qi < 0 ? raw : raw.slice(0, qi);
  const params = new URLSearchParams(qi < 0 ? '' : raw.slice(qi + 1));
  const parts = path.split('/').filter(Boolean).map((p) => safeDecode(p));
  const get = (k: string) => params.get(k) || null;
  if (parts[0] === 'connectors') {
    const id = parts[1] && parts[1] !== 'new' ? parts[1] : null;
    return { page: 'connector', id, type: get('type'), pkg: get('package'), ver: get('ver'), name: get('name') };
  }
  return { page: 'package', pid: parts[1] ?? null, ver: get('ver'), tab: parseTab(get('tab')), sel: get('sel'), job: get('job') };
}

function safeDecode(s: string): string {
  try {
    return decodeURIComponent(s);
  } catch {
    return s;
  }
}

function qs(pairs: [string, string | null | undefined][]): string {
  const p = new URLSearchParams();
  for (const [k, v] of pairs) if (v) p.set(k, v);
  const s = p.toString();
  return s ? `?${s}` : '';
}

export function packageHash(r: { pid: string | null; ver?: string | null; tab?: Tab; sel?: string | null; job?: string | null }): string {
  const base = r.pid ? `#/packages/${encodeURIComponent(r.pid)}` : '#/packages';
  return base + qs([['ver', r.ver], ['tab', r.tab && r.tab !== 'ov' ? r.tab : null], ['sel', r.sel], ['job', r.job]]);
}

export function connectorHash(r: { id?: string | null; type?: string | null; pkg?: string | null; ver?: string | null; name?: string | null }): string {
  const base = r.id ? `#/connectors/${encodeURIComponent(r.id)}` : '#/connectors/new';
  return base + qs([['type', r.type], ['package', r.pkg], ['ver', r.ver], ['name', r.name]]);
}
