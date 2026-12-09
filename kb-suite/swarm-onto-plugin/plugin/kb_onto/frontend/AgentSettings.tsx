import { useCallback, useEffect, useState } from 'react';
import { AGENTS } from './agents';
import { openConnectorTab, openKbPage, openNav, pluginRequest } from './hostAdapter';
import { CONNECTOR_TAB_KEY } from './navigate';

export interface AgentSetting {
  id: string; name: string; description: string; version: string; available: boolean; enabled: boolean; status: string;
}
export interface AgentSettingsData {
  agents: AgentSetting[];
  model: { name: string; deepanalyze: string };
  knowledge: { kbs: number | null; packages: number | null };
  datasources: { connectors: number | null; available: boolean };
  sandbox: { enabled: boolean };
  ontology_enabled: boolean;
}
export const AGENT_SETTINGS_CHANGED = 'kb-onto:agent-settings-changed';
const avatarFor = (id: string) => Object.values(AGENTS).find(a => a.template === id)?.avatar;
const count = (value: number | null, suffix: string) => value === null ? '暂时无法读取' : `${value} ${suffix}`;

export function AgentSettingsRows({ data, busy, onToggle }: {
  data: AgentSettingsData; busy: string; onToggle: (agent: AgentSetting) => void;
}) {
  return <div className="kbo-setting-card">
    {data.agents.map(agent => <div className="kbo-setting-agent" key={agent.id}>
      <img src={avatarFor(agent.id)} alt="" width={44} height={44} />
      <div className="kbo-setting-label"><b>{agent.name}</b>
        <span>{agent.description}{agent.version ? ` · v${agent.version}` : ''}
          {agent.status ? ` · ${agent.status}` : ''}</span>
      </div>
      <button type="button" role="switch" aria-label={`${agent.name}启用`} aria-checked={agent.enabled}
        title={agent.status || (agent.enabled ? '停用' : '启用')} disabled={!agent.available || Boolean(busy)}
        className={`kbo-setting-switch ${agent.enabled ? 'is-on' : ''}`} onClick={() => onToggle(agent)}>
        <span />
      </button>
    </div>)}
  </div>;
}

export function AgentSettings() {
  const [data, setData] = useState<AgentSettingsData | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [panel, setPanel] = useState<'knowledge' | 'sandbox' | null>(null);
  const load = useCallback(async () => {
    try {
      setData(await pluginRequest<AgentSettingsData>('plugin.kb_onto.settings', {}));
      setError('');
    } catch (err) { setError(err instanceof Error ? err.message : '设置暂时无法读取'); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const toggle = async (agent: AgentSetting) => {
    if (busy) return;
    setBusy(agent.id);
    try {
      const next = await pluginRequest<AgentSettingsData>('plugin.kb_onto.agent_toggle', { id: agent.id, enabled: !agent.enabled });
      setData(next);
      window.dispatchEvent(new CustomEvent(AGENT_SETTINGS_CHANGED, { detail: next }));
      setError('');
    } catch (err) { setError(err instanceof Error ? err.message : '状态未能保存'); }
    finally { setBusy(''); }
  };
  // before the first answer arrives the rows hold no value of their own
  const unread = error ? '暂时无法读取' : '读取中…';
  return <div className="kbo-settings" data-testid="kb-suite-agent-settings">
    <section>
      <div className="kbo-setting-heading"><h2>三方智能体</h2>
        <button type="button" className="kbo-setting-add" onClick={() => openNav('agents')}>＋ 添加</button>
      </div>
      {data ? <AgentSettingsRows data={data} busy={busy} onToggle={agent => void toggle(agent)} />
        : <div className="kbo-setting-card kbo-setting-note">正在读取智能体配置…</div>}
      {data && !data.ontology_enabled ? <p className="kbo-setting-caption">建模、消费暂未启用，启用对应服务后可在这里管理。</p> : null}
      {error ? <div role="alert" className="kbo-setting-error">{error} <button type="button" onClick={() => void load()}>重试</button></div> : null}
    </section>
    <section>
      <div className="kbo-setting-heading"><h2>共用设置</h2></div>
      <div className="kbo-setting-card">
        <button type="button" className="kbo-setting-link" onClick={() => window.dispatchEvent(new CustomEvent('jiuwen:settings-module', { detail: 'models' }))}>
          <b>模型</b><span>{data ? data.model.name || '未设置' : unread}<i>›</i></span>
        </button>
        <button type="button" className="kbo-setting-link" onClick={() => setPanel('knowledge')}>
          <b>知识</b><span>{data ? `${count(data.knowledge.kbs, '个知识库')} · ${count(data.knowledge.packages, '个本体包')}` : unread}<i>›</i></span>
        </button>
        <button type="button" className="kbo-setting-link" disabled={!data?.datasources.available}
          onClick={() => openConnectorTab(CONNECTOR_TAB_KEY)}>
          <b>数据源</b><span>{!data ? unread : data.datasources.available ? count(data.datasources.connectors, '个连接器') : '暂未启用'}<i>›</i></span>
        </button>
        <button type="button" className="kbo-setting-link" disabled={!data} onClick={() => setPanel('sandbox')}>
          <b>沙箱</b><span>{!data ? unread : data.sandbox.enabled ? '已开启' : '未开启'}<i>›</i></span>
        </button>
      </div>
      <p className="kbo-setting-caption">知识资源按当前账号权限提供。DeepAnalyze 使用引擎配置的模型{data?.model.deepanalyze ? `（${data.model.deepanalyze}）` : ''}。</p>
    </section>
    {panel ? <div className="kbo-setting-overlay" onClick={() => setPanel(null)}>
      <div role="dialog" aria-modal="true" aria-label={panel === 'knowledge' ? '知识设置' : '沙箱设置'}
        className="kbo-setting-dialog" onClick={e => e.stopPropagation()}>
        <div className="kbo-setting-heading"><h2>{panel === 'knowledge' ? '知识设置' : '沙箱设置'}</h2>
          <button type="button" aria-label="关闭" onClick={() => setPanel(null)}>×</button></div>
        {panel === 'knowledge' ? <>
          <button type="button" className="kbo-setting-link" onClick={() => openKbPage('')}>管理知识库 <span>›</span></button>
          <button type="button" className="kbo-setting-link" disabled={!data?.ontology_enabled} onClick={() => openNav('app:kb-onto')}>
            管理本体包 <span>{data?.ontology_enabled ? '›' : '暂未启用'}</span></button>
        </> : <p>隔离沙箱{data?.sandbox.enabled ? '已开启' : '尚未启用'}。DeepAnalyze 当前的文件与命令工具在引擎容器中执行。沙箱需要单独部署和连接，不能仅通过界面开关开启。</p>}
        <button type="button" className="kbo-setting-add" onClick={() => setPanel(null)}>完成</button>
      </div>
    </div> : null}
  </div>;
}
