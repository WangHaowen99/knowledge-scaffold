import { initEnterpriseTheme } from './theme.js';
initEnterpriseTheme();

import { Alert, Button, Select, Spin, message } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { renderApp } from '../bootstrap.jsx';
import { ACCESS_KEY, ROLE, errorText, isManagedBackend, requestManagement, resourceNames } from './management.js';
import { Theme } from './Controls.jsx';
import { libraryScope } from './overview.js';
import Icon from './Icon.jsx';
import Libraries from './Libraries.jsx';
import { Groups, Spaces } from './Policies.jsx';
import Roles from './Roles.jsx';
import Sharing from './Sharing.jsx';
import Administrators from './Administrators.jsx';
import Activity from './Activity.jsx';
import WeKnoraModels from './WeKnoraModels.jsx';
import './styles.css';

const pages = {
  libraries: ['知识库授权', 'BookOpen', Libraries],
  spaces: ['知识空间', 'FolderClosed', Spaces],
  roles: ['知识角色', 'ShieldCheck', Roles],
  groups: ['授权组', 'UsersRound', Groups],
  policy: ['共享策略', 'SlidersHorizontal', Sharing],
  scopes: ['管理范围', 'UserRound', Administrators],
  models: ['WeKnora 模型', 'Cpu', WeKnoraModels],
  events: ['操作审计', 'ListChecks', Activity],
};
const sections = { 资源管理: ['libraries', 'spaces'], 权限设置: ['roles', 'groups', 'policy'], 管理与审计: ['scopes', 'models', 'events'] };

function Workspace({ data, page, navigate, busy, change, denied }) {
  const names = useMemo(() => resourceNames(data), [data]);
  const [spaceId, setSpaceId] = useState();
  const [selection, setSelection] = useState({});
  const space = data.spaces.find((s) => s.space_id === spaceId)
    || data.spaces.find((s) => isManagedBackend(s.backend_id) && data.kbs.some((k) => k.space_id === s.space_id))
    || data.spaces[0];
  const scope = useMemo(() => libraryScope(data, selection), [data, selection]);
  const selectSpaces = (spaces) => {
    setSelection({ spaces });
    if (spaces.length === 1) setSpaceId(spaces[0]);
  };
  const selectLibrary = (id) => {
    const target = scope.libraries.find((k) => k.kb_id === id);
    if (target) setSpaceId(target.space_id);
    setSelection({ spaces: target ? [target.space_id] : scope.spaceIds, kb: target?.kb_id });
  };
  const go = (key, id) => {
    if (id && key === 'libraries') selectSpaces([id]);
    else if (id) setSpaceId(id);
    navigate(key);
  };
  const Page = pages[page][2];
  return (
    <>
      {data.directory_warning && <Alert type="warning" showIcon
        message={data.directory_warning + '暂停新增成员授权，仍可查看和撤销已有权限。'} />}
      <Page {...{ data, names, busy, change, denied, space, go, setSpaceId }}
        {...(page === 'libraries' ? { ...scope, selectLibrary, selectSpaces } : {})} />
    </>
  );
}

function Management() {
  const [data, setData] = useState(null);
  const [page, setPage] = useState('libraries');
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState(null);
  const pending = useRef(null);
  const [notice, context] = message.useMessage();

  const denied = useCallback((ex, checkingScope = false) => {
    pending.current?.abort();
    setData(null);
    setError({ message: errorText(ex), noScope: checkingScope && ex.status === 403 });
    setBusy(false);
  }, []);

  const load = useCallback(async (tenantId, change) => {
    pending.current?.abort();
    const controller = new AbortController();
    const { signal } = controller;
    pending.current = controller;
    setError(null);
    setBusy(true);
    if (!change) {
      notice.destroy('change');
      setData(null);
    }
    try {
      if (change) {
        try {
          await requestManagement(change.action, { ...change.body, tenant_id: tenantId }, signal);
        } catch (ex) {
          if (!signal.aborted && [400, 409, 422].includes(ex.status)) {
            notice.error({ key: 'change', content: errorText(ex) });
            return false;
          }
          if (!signal.aborted) denied(ex);
          return false;
        }
        if (signal.aborted) return false;
        notice.success({ key: 'change', content: change.success });
      }
      let view = await requestManagement('overview', tenantId ? { tenant_id: tenantId } : {}, signal);
      if (!tenantId && view.tenants.length === 1 && !signal.aborted) {
        view = await requestManagement('overview', { tenant_id: view.tenants[0].tenant_id }, signal);
      }
      if (!signal.aborted) setData(view);
      return !signal.aborted;
    } catch (ex) {
      if (!signal.aborted) denied(ex, true);
      return false;
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }, [notice, denied]);

  useEffect(() => {
    const onStorage = (event) => {
      if (event.key === ACCESS_KEY || event.key === null) load();
    };
    load();
    window.addEventListener('storage', onStorage);
    return () => {
      pending.current?.abort();
      window.removeEventListener('storage', onStorage);
    };
  }, [load]);

  const change = (action, body, success) => load(data.tenant_id, { action, body, success });
  const navigate = (key) => {
    setPage(key);
    window.scrollTo(0, 0);
  };
  const tenants = data?.tenants || [];
  const ready = data?.tenant_id && Object.hasOwn(ROLE, data.scope)
    && (data.scope !== 'space' || data.spaces.length > 0);
  const canConfigure = data?.scope === 'platform' && data.weknora_settings_enabled;
  const showModels = canConfigure && (page === 'models' || !tenants.length);
  const activePage = showModels ? 'models' : page === 'models' ? 'libraries' : page;
  const navigation = Object.entries(sections).map(([section, keys]) => [
    section, keys.filter((key) => key === 'models' ? canConfigure : ready),
  ]).filter(([, keys]) => keys.length);
  const unavailable = error?.noScope || (data && !showModels && !ready && (data.tenant_id || !tenants.length));

  return (
    <div className="knowledge-admin">
      {context}
      <aside>
        <div className="brand controls"><span><Icon name="LibraryBig" size={18} /></span><h1>知识权限管理</h1></div>
        {navigation.length > 0 && <nav aria-label="知识权限管理">
          {navigation.map(([section, keys]) => (
            <section key={section}>
              <h3>{section}</h3>
              {keys.map((key) => <button key={key} disabled={busy} aria-current={key === activePage ? 'page' : undefined}
                onClick={() => navigate(key)}><Icon name={pages[key][1]} size={16} /><span>{pages[key][0]}</span></button>)}
            </section>
          ))}
        </nav>}
        <footer>
          <Button type="text" loading={busy} icon={<Icon name="RefreshCcw" size={15} />}
            onClick={() => load(data?.tenant_id)}>刷新</Button>
          <small>管理身份不包含内容权限</small>
        </footer>
      </aside>
      <div className="workspace">
        <header className="row">
          <div className="controls tenant-bar">
            {tenants.length > 0 && <label htmlFor="tenant">当前组织</label>}
            {tenants.length > 0 && <Select id="tenant" aria-label="切换组织" className="tenant-select"
              variant="borderless" prefix={<Icon name="Building2" size={15} />} placeholder="请选择组织"
              showSearch optionFilterProp="label" value={data.tenant_id ?? undefined} disabled={busy}
              onChange={(id) => load(id)} options={tenants.map((t) => ({ value: t.tenant_id, label: t.name || t.tenant_id }))} />}
          </div>
          {(ready || canConfigure) && <div className="person identity-pill"><span className="avatar brand-solid">我</span><span className="identity-role">{ROLE[data.scope]}</span></div>}
        </header>
        <main>
          {!data && busy && <div className="empty"><Spin /><p>正在获取管理范围…</p></div>}
          {unavailable ? (
            <section className="empty"><Icon name="LockKeyhole" size={32} />
              <h2>当前账号暂无可管理的组织或空间</h2>
              <p>请联系平台或组织知识管理员指派管理范围。知识库所有者可以在工作台的知识插件中管理自己的共享。</p>
              <Button onClick={() => load()}>重新获取管理范围</Button>
            </section>
          ) : error && <Alert type="error" message={error.message} showIcon
            action={<Button size="small" onClick={() => load()}>重新加载</Button>} />}
          {showModels && <WeKnoraModels denied={denied} />}
          {data && !showModels && !data.tenant_id && tenants.length > 0 && (
            <section className="tenant-picker">
              <h2>选择要管理的组织 <span className="count">{tenants.length} 个</span></h2>
              <div className="tenant-options">
                {tenants.map((t) => <Button key={t.tenant_id} disabled={busy} onClick={() => load(t.tenant_id)}>
                  <Icon name="Building2" /><span>{t.name || t.tenant_id}</span><Icon name="ChevronRight" />
                </Button>)}
              </div>
            </section>
          )}
          {ready && !showModels && <Workspace key={JSON.stringify([data.tenant_id, data.scope])}
            page={activePage} {...{ data, navigate, busy, change, denied }} />}
        </main>
      </div>
    </div>
  );
}

renderApp(() => <Theme><Management /></Theme>);
