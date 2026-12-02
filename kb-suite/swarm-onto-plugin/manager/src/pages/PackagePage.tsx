// 本体包 page: package and version tree on the left, header with tabs, one tab body.

import { useEffect, useMemo, useRef, useState } from 'react';
import type { Go } from '../App.tsx';
import type { PackageSummary, SearchHit, VersionInfo } from '../api/types.ts';
import { navigate } from '../host.ts';
import { firstChar, mmdd, packageMeta, packageTile, shortVersion, TYPE_CLS, TYPE_LABEL } from '../logic/format.ts';
import { packageHash, type PackageRoute, type Tab } from '../logic/route.ts';
import { Kt, Spin, Tap, inStyle } from '../ui/common.tsx';
import { Icon } from '../ui/Icon.tsx';
import { invalidate, useApi, useLoad } from '../ui/load.ts';
import { DataSourceTab } from './DataSource.tsx';
import { FilesTab } from './Files.tsx';
import { GraphTab } from './Graph.tsx';
import { LineageTab } from './Lineage.tsx';
import { OverviewTab } from './Overview.tsx';
import { SettingsTab } from './Settings.tsx';

export type PkgCtx = {
  pid: string;
  pkg: PackageSummary;
  ver: string;
  versions: VersionInfo[];
  isCurrent: boolean;
  route: PackageRoute;
  // move inside the page: same package, maybe another tab / selection / version
  move: (patch: { tab?: Tab; sel?: string | null; ver?: string; job?: string | null }, opts?: { replace?: boolean }) => void;
  ask: () => void;
  build: () => void;
};

const TAB_LABEL: [Tab, string][] = [['ov', '概览'], ['g', '图谱'], ['f', '文件'], ['l', '血缘'], ['ds', '数据源'], ['set', '设置']];

export function PackagePage({ route, go }: { route: PackageRoute; go: Go }) {
  const api = useApi();
  const list = useLoad('pkgs', () => api.packages());
  const pkgs = list.data ?? [];
  const pid = route.pid ?? pkgs[0]?.id ?? null;
  const pkg = pkgs.find((p) => p.id === pid) ?? null;
  const versions = useLoad(pid ? `p:${pid}:versions` : null, () => api.versions(pid as string));
  const vers = versions.data ?? [];
  const ver = route.ver ?? pkg?.current_version ?? pkg?.latest_version ?? vers[0]?.version ?? null;
  const [newVersion, setNewVersion] = useState<string | null>(null);

  // live updates for this package: list, versions, overview, mapping
  useEffect(() => {
    if (!pid) return undefined;
    return api.packageEvents(pid, {
      event: (_seq, event, data) => {
        const d = data as { package_id?: string; version?: string } | null;
        if (d?.package_id && d.package_id !== pid) return;
        invalidate('pkgs');
        if (event === 'version.created') {
          invalidate(`p:${pid}:versions`);
          if (d?.version) setNewVersion(d.version);
        }
        if (event === 'package.updated') invalidate(`p:${pid}:versions`);
        if (event === 'mapping.updated' || event === 'evaluation.updated' || event === 'version.created') invalidate(`p:${pid}:`);
      },
    });
  }, [api, pid]);

  // each tab remembers its own selection while the same version is open
  const memory = useRef<{ key: string; sel: Partial<Record<Tab, string | null>> }>({ key: '', sel: {} });
  const memKey = `${pid}@${ver}`;
  if (memory.current.key !== memKey) memory.current = { key: memKey, sel: {} };
  memory.current.sel[route.tab] = route.sel;

  const move: PkgCtx['move'] = (patch, opts) => {
    if (!pid) return;
    const tab = patch.tab ?? route.tab;
    const tabChanged = patch.tab !== undefined && patch.tab !== route.tab;
    const sel = patch.sel !== undefined ? patch.sel : tabChanged ? memory.current.sel[tab] ?? null : route.sel;
    const job = patch.job !== undefined ? patch.job : tabChanged ? null : route.job;
    go(packageHash({ pid, ver: patch.ver ?? ver, tab, sel, job }), opts);
  };

  const isCurrent = Boolean(pkg && ver && (vers.find((v) => v.version === ver)?.is_current ?? pkg.current_version === ver));
  const ask = () => navigate({ kind: 'task', agent: 'kb-consumer', intent: 'ask', package: pkg ? { id: pkg.id, name: pkg.name, version: ver } : undefined });
  const build = () => navigate({ kind: 'task', agent: 'kb-modeling', intent: 'build', package: pkg ? { id: pkg.id, name: pkg.name, version: ver } : undefined });

  return (
    <>
      <Tree pkgs={pkgs} pid={pid} ver={ver} vers={vers} newVersion={newVersion} go={go} />
      <main className="main" id="omain">
        {list.error && <div className="errline"><Icon name="x" />{list.error.message}</div>}
        {!list.loading && !pkgs.length && !list.error && <Empty />}
        {!list.loading && route.pid && pkgs.length > 0 && !pkg && <div className="errline"><Icon name="x" />找不到这个本体包，可能已删除或没有权限</div>}
        {pkg && ver && (
          <>
            <Head pkg={pkg} ver={ver} isCurrent={isCurrent} tab={route.tab} move={move} ask={ask} build={build} />
            <TabBody ctx={{ pid: pkg.id, pkg, ver, versions: vers, isCurrent, route, move, ask, build }} />
          </>
        )}
        {pkg && !ver && !versions.loading && <BuildingNote pkg={pkg} build={build} />}
      </main>
    </>
  );
}

function TabBody({ ctx }: { ctx: PkgCtx }) {
  const key = `${ctx.pid}@${ctx.ver}`;
  switch (ctx.route.tab) {
    case 'g':
      return <GraphTab key={key} ctx={ctx} />;
    case 'f':
      return <FilesTab key={key} ctx={ctx} />;
    case 'l':
      return <LineageTab key={key} ctx={ctx} />;
    case 'ds':
      return <DataSourceTab key={key} ctx={ctx} />;
    case 'set':
      return <SettingsTab key={key} ctx={ctx} />;
    default:
      return <OverviewTab key={key} ctx={ctx} />;
  }
}

function Empty() {
  const create = () => navigate({ kind: 'task', agent: 'kb-modeling', intent: 'new' });
  return (
    <div className="empty2">
      还没有本体包
      <Tap className="btn pri sm" onClick={create}>用建模智能体新建</Tap>
    </div>
  );
}

function BuildingNote({ pkg, build }: { pkg: PackageSummary; build: () => void }) {
  return (
    <>
      <div className="hd1"><h1>{pkg.name}</h1>{pkg.status === 'building' ? <span className="pill run"><Spin />构建中</span> : <span className="chip">草稿</span>}<span className="sp" /></div>
      <div className="desc">{pkg.description}</div>
      <div className="empty2">
        还没有发布的版本
        <Tap className="btn sm" onClick={build}>继续构建</Tap>
      </div>
    </>
  );
}

// ---------- tree ----------
function Tree({ pkgs, pid, ver, vers, newVersion, go }: { pkgs: PackageSummary[]; pid: string | null; ver: string | null; vers: VersionInfo[]; newVersion: string | null; go: Go }) {
  const [searching, setSearching] = useState(false);
  const [q, setQ] = useState('');
  const shown = useMemo(() => (q.trim() ? pkgs.filter((p) => p.name.includes(q.trim())) : pkgs), [pkgs, q]);
  const create = () => navigate({ kind: 'task', agent: 'kb-modeling', intent: 'new' });
  const openPkg = (id: string) => go(packageHash({ pid: id }));
  const openVer = (v: string) => pid && go(packageHash({ pid, ver: v }), { replace: true });

  return (
    <aside className="tree" id="otree">
      <div className="th">
        {searching ? (
          <input autoFocus value={q} placeholder="搜索本体包" onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === 'Escape' && (setSearching(false), setQ(''))} />
        ) : (
          <b>本体包</b>
        )}
        <Tap className="ib" title="搜索" onClick={() => { setSearching(!searching); setQ(''); }}><Icon name={searching ? 'x' : 'search'} /></Tap>
        <Tap className="ib" title="新建" onClick={create}><Icon name="plus" /></Tap>
      </div>
      <div className="nodes">
        {shown.map((p, i) => {
          const open = p.id === pid;
          const idx = pkgs.indexOf(p);
          const rows = [
            <PkgRow key={p.id} p={p} all={pkgs} tile={packageTile(idx)} open={open} tag={tagOf(p, open ? ver : null)} onClick={() => openPkg(p.id)} />,
          ];
          if (open) {
            rows.push(...vers.map((v) => (
              <div
                key={`v${v.version}`}
                className={`nd ver${v.version === ver ? ' on' : ''}`}
                style={{ paddingLeft: 40, ...(v.version === newVersion ? inStyle() : {}) }}
                data-k={`ver:${v.version}`}
                role="button"
                tabIndex={0}
                onClick={() => openVer(v.version)}
              >
                <i className="vd" />
                <span className="nm">v{v.version}</span>
                <span className="vt2">{v.is_current && <span className="cur">当前</span>}{mmdd(v.created_at)}</span>
              </div>
            )));
            if (i < shown.length - 1) rows.push(<div key="sep" className="sep" />);
          }
          return rows;
        })}
      </div>
    </aside>
  );
}

function tagOf(p: PackageSummary, ver: string | null): string {
  if (p.status === 'draft') return '草稿';
  if (p.status === 'building') return p.latest_version ? `v${shortVersion(p.latest_version)}` : '新建';
  const v = ver ?? p.current_version ?? p.latest_version;
  return v ? `v${v}` : '';
}

function PkgRow({ p, all, tile, open, tag, onClick }: { p: PackageSummary; all: PackageSummary[]; tile: string; open: boolean; tag: string; onClick: () => void }) {
  return (
    <div className="nd kb" style={{ paddingLeft: 6 }} role="button" tabIndex={0} onClick={onClick} data-k={`pkg:${p.id}`}>
      <span className="cv"><Icon name={open ? 'down' : 'right'} /></span>
      <Kt cls={tile} ch={firstChar(p.name)} />
      <span className="kx">
        <span className="nm">{p.name}</span>
        <span className="km">
          {p.status === 'building' ? <><Spin />构建中</> : packageMeta(p, all)}
          {tag && <span className="btag">{tag}</span>}
        </span>
      </span>
    </div>
  );
}

// ---------- header ----------
function Head({ pkg, ver, isCurrent, tab, move, ask, build }: { pkg: PackageSummary; ver: string; isCurrent: boolean; tab: Tab; move: PkgCtx['move']; ask: () => void; build: () => void }) {
  return (
    <>
      <div className="hd1"><h1>{pkg.name}</h1><span className="chip">v{ver}</span>{isCurrent && <span className="pill">当前</span>}<span className="sp" /></div>
      <div className="desc">{pkg.description}</div>
      <div className="tabs">
        {TAB_LABEL.map(([k, t]) => (
          <Tap key={k} className={`tab${tab === k ? ' on' : ''}`} k={`otab:${k}`} onClick={() => move({ tab: k }, { replace: true })}>{t}</Tap>
        ))}
        <span className="sp" />
        <div className="tools">
          <SearchBox pid={pkg.id} ver={ver} move={move} />
          <Tap className="btn" k="ask" onClick={ask}>提问</Tap>
          <Tap className="btn pri" k="build" onClick={build}>继续构建</Tap>
        </div>
      </div>
    </>
  );
}

function SearchBox({ pid, ver, move }: { pid: string; ver: string; move: PkgCtx['move'] }) {
  const api = useApi();
  const [active, setActive] = useState(false);
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [hov, setHov] = useState(0);

  useEffect(() => {
    const s = q.trim();
    if (!s) {
      setHits(null);
      return undefined;
    }
    let live = true;
    const t = window.setTimeout(() => {
      api.search(pid, ver, s).then((h) => live && (setHits(h), setHov(0)), () => live && setHits([]));
    }, 180);
    return () => {
      live = false;
      window.clearTimeout(t);
    };
  }, [api, pid, ver, q]);

  const pick = (h: SearchHit) => {
    setActive(false);
    setQ('');
    if (h.id && h.type === 'object') move({ tab: 'g', sel: h.id });
    else if (h.path) move({ tab: 'f', sel: h.path });
    else if (h.id) move({ tab: 'l', sel: h.id });
  };

  if (!active) {
    return (
      <Tap className="sbox" style={{ width: 220 }} k="search" onClick={() => setActive(true)}>
        <Icon name="search" /><span className="q">搜索对象、规则、文件</span>
      </Tap>
    );
  }
  return (
    <div className="sbox act" style={{ width: 300 }}>
      <Icon name="search" />
      <input
        autoFocus
        value={q}
        placeholder="搜索对象、规则、文件"
        onChange={(e) => setQ(e.target.value)}
        onBlur={() => window.setTimeout(() => setActive(false), 150)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') setActive(false);
          if (e.key === 'ArrowDown') setHov((h) => Math.min((hits?.length ?? 1) - 1, h + 1));
          if (e.key === 'ArrowUp') setHov((h) => Math.max(0, h - 1));
          if (e.key === 'Enter' && hits?.[hov]) pick(hits[hov]);
        }}
      />
      {hits && (
        <div className="sres">
          {hits.length === 0 && <div className="none">没有找到</div>}
          {hits.map((h, i) => (
            <div key={`${h.id ?? h.path}-${i}`} className={`mi${i === hov ? ' hov' : ''}`} onMouseDown={() => pick(h)}>
              <div className="r1">{h.type && <i className={`dt c-${TYPE_CLS[h.type] || 'ent'}`} />}{h.title}{h.type && <span className={`tp ${TYPE_CLS[h.type]}`}>{TYPE_LABEL[h.type]}</span>}</div>
              {(h.snippet || h.path) && <div className="r2">{h.snippet ?? h.path}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
