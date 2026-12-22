// 插件中心 3 页共用（设计稿 pages-60-plugins.js 的 plSideNav、PL_CAT）：左栏（浏览分类、本项目、管理员）、「启用到」哪个项目。
import { useEffect, useState } from 'react';
import { useApp } from '../../app/context.js';
import { navigate, pagePath } from '../../app/router.js';
import { SNav } from '../../shell/SideNav.jsx';
import { can } from '../../state/roles.js';
import { Chip } from '../../ui/index.jsx';
import { OPTIONAL_CATEGORIES, PACK_CATEGORIES } from './catalogModel.js';
import { selectedPluginProject } from './projectSelection.js';
import '../../styles/plugins.css';

// 分类与图标底色的定义在 catalogModel.js（纯逻辑，单测用），这里照旧导出
export { PACK_CATEGORIES, PACK_ICON_CLASS } from './catalogModel.js';

/**
 * 只有地址参数 ?project= 或本次明确选择的项目才进入项目视角；全局入口不沿用历史选择。
 * 返回 { projectId, setProjectId, projects, ready }；projects 为 P-01 的卡片（未归档），ready 表示项目列表已取到。
 * enabled=false 时不取项目列表（左栏已经拿到项目时用）。
 */
export function usePluginProject(route, { enabled = true } = {}) {
  const { api } = useApp();
  const [projects, setProjects] = useState(null);
  const [loadError, setLoadError] = useState(false);
  useEffect(() => {
    if (!enabled) return undefined;
    let alive = true;
    async function loadProjects() {
      try {
        const items = [];
        let cursor = '';
        do {
          const page = await api.projects({ limit: 200, ...(cursor ? { cursor } : {}) });
          items.push(...(page.items || []).filter((p) => !p.archived));
          cursor = page.next_cursor || '';
        } while (cursor && alive);
        if (alive) { setProjects(items); setLoadError(false); }
      } catch {
        if (alive) { setProjects([]); setLoadError(true); }
      }
    }
    loadProjects();
    return () => { alive = false; };
  }, [api, enabled]);
  const requested = route?.query?.project || '';
  const projectId = selectedPluginProject(projects, requested);
  const setProjectId = (id) => {
    const query = { ...(route?.query || {}) };
    if (id) query.project = id;
    else delete query.project;
    navigate(pagePath(route?.name || 'plugins'), query);
  };
  return { projectId, setProjectId, projects: projects || [], ready: !enabled || projects !== null,
    invalidProject: !!requested && projects !== null && !loadError && !projectId, loadError };
}

/**
 * 左栏。active 是分类键（all、capability…、inst、upd）或 'up'（上传与审核）。
 * counts 为 PL-01 的 counts；没传时按全局目录取，不推断项目。
 * onCat 没传时点分类跳到插件中心（?cat=）。
 */
export function PluginsNav({ active, counts: given, onCat, projectId }) {
  const { api, user } = useApp();
  const [fetched, setFetched] = useState(null);
  const pid = projectId || null;
  useEffect(() => {
    if (given !== undefined) return undefined;
    let alive = true;
    api.packs(pid ? { project_id: pid } : undefined).then((r) => alive && setFetched({ pid, counts: r.counts || {} })).catch(() => {});
    return () => { alive = false; };
  }, [api, given, pid]);
  const counts = given ?? (fetched?.pid === pid ? fetched.counts : {});
  const n = (k) => <span className="xs faint num">{counts[k] ?? ''}</span>;
  const item = (key, title, icon, extra) => (onCat ? { key, title, icon, extra } : { key, title, icon, extra, go: 'plugins', query: key === 'all' ? undefined : { cat: key } });
  const cats = Object.entries(PACK_CATEGORIES)
    .filter(([k]) => !OPTIONAL_CATEGORIES.includes(k) || counts[k] > 0)
    .map(([k, [t, i]]) => item(k, t, i, n(k)));
  return (
    <SNav
      active={active}
      onPick={onCat}
      groups={[
        { title: '浏览', items: [item('all', '全部', 'grid', n('all')), ...cats] },
        ...(pid ? [{
          title: '本项目',
          items: [
            item('inst', '已启用', 'check', n('enabled')),
            item('upd', '可更新', 'refresh', counts.updatable ? <Chip tone="amber" sm>{counts.updatable}</Chip> : null),
          ],
        }] : []),
        can(user, 'admin')
          ? { title: '管理员', items: [{ key: 'up', title: '上传与审核', icon: 'upload', go: 'plugin-upload' }] }
          : { title: '我的', items: [{ key: 'up', title: '我的上传', icon: 'upload', go: 'plugin-upload' }] },
      ]}
    />
  );
}
