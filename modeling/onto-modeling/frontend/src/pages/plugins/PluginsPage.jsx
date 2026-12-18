// 插件中心（设计稿 plugins）：PL-01 目录（带「启用到」的项目算本项目视角的状态与推荐）、PL-05 待生效的是什么、
// 启用（PL-03 → PL-06）、更新（PL-03 → 更新弹窗或直接 PL-07）。
import { useCallback, useEffect, useRef, useState } from 'react';
import { useApp } from '../../app/context.js';
import { toast } from '../../app/toast.jsx';
import { navigate, pagePath } from '../../app/router.js';
import { errorText } from '../../api/errors.js';
import { pluginDevEnabled } from '../../lib/features.js';
import { PageHead, ShellG } from '../../shell/Shell.jsx';
import {
  Button, Empty, Icon, Inp, Note, Select,
} from '../../ui/index.jsx';
import { PackCard, RecBar } from './catalogCards.jsx';
import { usePackActions } from './catalogDialogs.jsx';
import { catOf, devSkillOf, sectionsOf } from './catalogModel.js';
import { PluginsNav, usePluginProject } from './parts.jsx';

export default function PluginsPage({ route }) {
  const { api, services, config } = useApp();
  const { projectId, setProjectId, projects, ready, invalidProject, loadError } = usePluginProject(route);
  const cat = catOf(route.query);
  const devSkill = pluginDevEnabled(config) ? devSkillOf(cat) : null;
  // ?pack= 来自助手推荐卡：搜索框先填上这个包
  const [q, setQ] = useState(route.query?.pack || '');
  const [data, setData] = useState(null);
  const [loadedFor, setLoadedFor] = useState(null);
  const [error, setError] = useState(null);
  const [pending, setPending] = useState({});
  const [enabledNotice, setEnabledNotice] = useState(null);
  // 推荐只在换项目时取一次：处理过的那条留着，按钮换成「已启用」「已更新」（设计稿）
  const [recs, setRecs] = useState({ pid: undefined, items: [] });
  const seq = useRef(0);
  const scope = projectId || 'global';
  const scopeRef = useRef(scope);
  scopeRef.current = scope;

  const load = useCallback(async () => {
    const target = projectId || 'global';
    if (!ready || scopeRef.current !== target) return;
    const n = ++seq.current;
    try {
      const [r, pp] = await Promise.all([
        api.packs(projectId ? { project_id: projectId } : undefined),
        projectId ? api.projectPacks(projectId).catch(() => null) : null,
      ]);
      if (n !== seq.current || scopeRef.current !== target) return;
      setData(r);
      setLoadedFor(target);
      setError(null);
      setPending(Object.fromEntries((pp?.items || []).filter((p) => p.pending).map((p) => [p.name, p.pending])));
      setRecs((s) => (s.pid === projectId ? s : { pid: projectId, items: r.recommendations || [] }));
    } catch (e) {
      if (n === seq.current && scopeRef.current === target) setError({ target, message: errorText(e) });
    }
  }, [api, projectId, ready]);
  useEffect(() => {
    // Discard an old project's response before rendering the new project's cards.
    seq.current += 1;
    setError(null);
    setEnabledNotice(null);
    load();
  }, [load]);

  const projectName = projects.find((p) => p.id === projectId)?.name;
  const actions = usePackActions({ projectId, projectName, onChanged: (enabled, target = enabled?.projectId) => {
    if (enabled && target === projectId) setEnabledNotice(enabled);
    if (target === projectId) load();
  } });
  const currentError = ready && error?.target === scope ? error.message : null;
  const currentData = ready && loadedFor === scope && !currentError ? data : null;
  const items = currentData?.items || [];
  const sections = sectionsOf(items, { cat, q });
  const recItems = recs.items || [];
  const pickCat = (k) => {
    const rest = { ...(route.query || {}) };
    delete rest.cat;
    navigate(pagePath('plugins'), k === 'all' ? rest : { ...rest, cat: k });
  };

  return (
    <ShellG active="plugins" side={<PluginsNav active={cat} counts={currentData ? currentData.counts : {}} onCat={pickCat} projectId={projectId} />}>
      {/* 管理员装进平台给所有人用，普通用户装给自己用（ADR-0079）；都从这里进 */}
      <PageHead
        title="插件中心"
        actions={(
          <>
            {devSkill ? (
              <Button icon="download" onClick={() => services.download(devSkill.path, devSkill.filename).catch((e) => toast(errorText(e), 'alert'))}>
                下载开发 Skill
              </Button>
            ) : null}
            <Button kind="primary" icon="upload" onClick={() => navigate(pagePath('plugin-upload'))}>安装插件</Button>
          </>
        )}
      />
      <div className="pl-bar">
        <Inp w={300} icon="search" placeholder="搜索插件名称、ID 或用途…" value={q} onChange={(e) => setQ(e.target.value)} />
        <span className="sp" />
        <span className="xs muted">管理项目</span>
        {projects.length ? (
          <Select w="230px" icon="pkg" className={!projectId ? 'pl-project-select-needed' : undefined} value={projectId} placeholder="请选择项目" options={projects.map((p) => ({ value: p.id, label: p.name }))} onChange={setProjectId} />
        ) : <span className="xs faint">{!ready ? '正在读取项目…' : loadError ? '项目列表读取失败，请刷新页面' : '还没有项目'}</span>}
      </div>
      {!projectId && ready && projects.length && !loadError && !invalidProject ? (
        <div className="pl-project-guide" role="status">
          <span className="pl-project-guide-icon"><Icon name="pkg" size={18} /></span>
          <div><strong>先选择要管理的项目</strong><p>在上方“管理项目”选择目标项目后，可查看该项目的启用状态并启停插件。</p></div>
        </div>
      ) : null}
      {!projectId && ready && !projects.length && !loadError ? (
        <div className="pl-project-guide" role="status">
          <span className="pl-project-guide-icon"><Icon name="pkg" size={18} /></span>
          <div><strong>还没有可管理的项目</strong><p>新建项目后，即可选择目标项目并管理插件。</p></div>
          <Button size="sm" kind="soft" onClick={() => navigate(pagePath('create'))}>新建项目</Button>
        </div>
      ) : null}
      {!projectId && (loadError || invalidProject) ? <Note tone="amber" className="mt12">{loadError ? '无法读取项目列表，请刷新页面后再选项目。' : '指定的项目不可用，请重新选择项目。'}</Note> : null}
      {enabledNotice?.projectId === projectId ? <Note tone="teal" className="mt12">已将{enabledNotice.packLabel}启用到「{enabledNotice.projectName}」。<Button size="xs" onClick={() => navigate(pagePath('proj-settings', projectId), { section: 'plugins' })}>查看该项目插件</Button></Note> : null}
      {currentData && projectId && recs.pid === projectId && recItems.length ? <RecBar recs={recItems} items={items} busy={actions.busy} onAction={actions.act} /> : null}
      {currentError ? (
        <Note tone="red" className="mt16">插件目录没有读出来：{currentError} <Button size="xs" onClick={load}>重试</Button></Note>
      ) : null}
      {!currentData && !currentError ? <div className="row mt16 sm muted"><span className="spin" />正在读取插件目录…</div> : null}
      {currentData && !projectId && (cat === 'inst' || cat === 'upd') ? <Empty icon="pkg" title="先选择项目">选定项目后查看已启用和可更新的插件。</Empty> : null}
      {currentData && (projectId || (cat !== 'inst' && cat !== 'upd')) ? sections.map((s) => (
        <div key={s.key}>
          <div className="pl-sec"><h3>{s.title}</h3></div>
          <div className="pl-grid">
            {s.items.map((p) => (
              <PackCard
                key={p.name}
                p={p}
                projectId={projectId}
                pendingKind={pending[p.name]?.kind}
                busy={actions.busy === p.name}
                onAction={actions.act}
              />
            ))}
          </div>
        </div>
      )) : null}
      {currentData && (projectId || (cat !== 'inst' && cat !== 'upd')) && !sections.length ? <Empty icon="search" title="没有匹配的插件" /> : null}
      {actions.dialogs}
    </ShellG>
  );
}
