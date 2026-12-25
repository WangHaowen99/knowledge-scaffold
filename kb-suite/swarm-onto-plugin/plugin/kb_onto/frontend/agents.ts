// The four agents of the task page: Swarm's own Jiuwen and three experts (template IDs agreed with the expert
// packages). Texts and avatars as in the design prototype.
import { useAgentCatalogStore } from '@/stores/agentCatalogStore';
import jiuwenAvatar from './img/jiuwen.png';
import modelingAvatar from './img/modeling.png';
import consumerAvatar from './img/consumer.png';
import deepanalyzeAvatar from './img/deepanalyze.png';

export type AgentKey = 'jiuwen' | 'model' | 'consume' | 'da';

export interface AgentInfo {
  key: AgentKey;
  /** expert template ID; null for Jiuwen */
  template: string | null;
  name: string;
  title: string;
  avatar: string;
  placeholder: string;
  suggestions: string[];
  /** `agent` of the session context (ontology-agent/v1 §3) */
  contextAgent: 'modeling' | 'consumer' | null;
}

export const AGENTS: Record<AgentKey, AgentInfo> = {
  jiuwen: {
    key: 'jiuwen', template: null, name: 'Jiuwen', title: '轻松解决工作每个问题！', avatar: jiuwenAvatar,
    placeholder: '需要帮你做些什么？输入“/”快速引用技能及指令',
    suggestions: ['入冬后换热站巡检要注意什么？', '把上周的值班记录整理成周报', '查一下最新的供热价格政策'],
    contextAgent: null,
  },
  model: {
    key: 'model', template: 'kb-modeling', name: '建模', title: '本体包构建', avatar: modelingAvatar,
    placeholder: '说说要构建或修改什么',
    suggestions: ['用新上传的检修记录补充设备对象', '给换热站运维本体补齐二次网的规则', '检查哪些对象还没映射到数据'],
    contextAgent: 'modeling',
  },
  consume: {
    key: 'consume', template: 'kb-consumer', name: '消费', title: '本体包消费', avatar: consumerAvatar,
    placeholder: '问一个业务问题',
    suggestions: ['3 号站昨天的失水率是多少？超限了吗？', '补水泵频繁启停可能是什么原因？', '本周哪些站的供水温度低于设定值？'],
    contextAgent: 'consumer',
  },
  da: {
    key: 'da', template: 'deepanalyze', name: 'DeepAnalyze', title: '长程分析', avatar: deepanalyzeAvatar,
    placeholder: '交给 DeepAnalyze 的长程分析任务',
    suggestions: ['对比近三年一次网失水率的变化', '汇总 2025 年检修记录里的高频故障', '写一份补水系统运行分析报告'],
    contextAgent: null,
  },
};

export const AGENT_ORDER: AgentKey[] = ['jiuwen', 'model', 'consume', 'da'];

type Template = string | null | undefined;

/** Only a known native persona shares Jiuwen's knowledge context. */
export function agentOf(template: Template, catalog = useAgentCatalogStore.getState().catalog): AgentInfo | null {
  if (!template) return AGENTS.jiuwen;
  for (const key of AGENT_ORDER) {
    if (AGENTS[key].template === template) return AGENTS[key];
  }
  const expert = catalog?.find(item => item.id === template)
    ?? catalog?.find(item => item.runtimePackageName === template);
  return expert && !expert.runtime?.provider_name?.trim() ? AGENTS.jiuwen : null;
}

export function useAgentOf(template: Template): AgentInfo | null {
  return useAgentCatalogStore(state => agentOf(template, state.catalog));
}

/** Modeling and consumer agents run on onto-hub and get the knowledge-base and package pickers. */
export function isOntologyAgent(agent: AgentInfo | null): boolean {
  return agent?.key === 'model' || agent?.key === 'consume';
}

/** The package picker is for the agents that work on a package; Jiuwen and DeepAnalyze get the knowledge bases only. */
export function picksPackage(agent: AgentInfo | null): boolean {
  return isOntologyAgent(agent);
}

/** Agents an administrator switched off in the settings (ontology-agent/v1 §7 `enabled: false`). Jiuwen is
 * Swarm's own and always shown; when onto-hub cannot be asked nothing is hidden. */
export function disabledTemplates(listed: unknown): Set<string> {
  const out = new Set<string>();
  if (!Array.isArray(listed)) return out;
  for (const item of listed) {
    const entry = item as { id?: unknown; enabled?: unknown };
    if (typeof entry.id === 'string' && entry.enabled === false) out.add(entry.id);
  }
  return out;
}
