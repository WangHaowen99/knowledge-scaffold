// The agent switcher between the welcome title and the composer (design prototype: paintHome #ags). Choosing
// sets the expert of the conversation being written; a conversation with messages keeps its expert, so the
// switcher shows only before the first message, as in the design.
import { useEffect, useState } from 'react';
import { AGENT_ORDER, AGENTS, agentOf, useAgentOf, disabledTemplates } from '../agents';
import { hubGet } from '../api';
import { chooseAgent, useChosenTemplate, pluginRequest } from '../hostAdapter';
import { AGENT_SETTINGS_CHANGED, type AgentSettingsData } from '../AgentSettings';

/** Optional experts stay hidden until the deployment settings confirm they are enabled. */
function useDisabledTemplates(): Set<string> {
  const [disabled, setDisabled] = useState<Set<string>>(() => new Set(
    AGENT_ORDER.flatMap(key => AGENTS[key].template ? [AGENTS[key].template as string] : []),
  ));
  useEffect(() => {
    let live = true;
    const update = (data: Pick<AgentSettingsData, 'agents'>) => { if (live) setDisabled(disabledTemplates(data.agents)); };
    pluginRequest<Pick<AgentSettingsData, 'agents'>>('plugin.kb_onto.settings', { agents_only: true }).then(update).catch(() => {
      hubGet<unknown>('/v1/agents').then(listed => { if (live) setDisabled(disabledTemplates(listed)); }).catch(() => undefined);
    });
    const changed = (event: Event) => update((event as CustomEvent<AgentSettingsData>).detail);
    window.addEventListener(AGENT_SETTINGS_CHANGED, changed);
    return () => {
      live = false;
      window.removeEventListener(AGENT_SETTINGS_CHANGED, changed);
    };
  }, []);
  return disabled;
}

export interface SwitcherProps {
  sessionId?: string;
  hasHistory: boolean;
  ensureSession?(): Promise<string | null>;
}

export function Switcher({ sessionId, hasHistory }: SwitcherProps) {
  const chosen = useChosenTemplate(sessionId);
  const disabled = useDisabledTemplates();
  const current = useAgentOf(chosen);
  if (hasHistory) return null;
  return (
    <div className="kbo-root kbo-switch">
      <div className="kbo-agents" role="radiogroup" aria-label="智能体">
        {AGENT_ORDER.filter((key) => !AGENTS[key].template || !disabled.has(AGENTS[key].template as string)).map((key) => {
          const agent = AGENTS[key];
          const on = current?.key === key;
          return (
            <span key={key} className={on ? 'kbo-on' : ''} role="radio" aria-checked={on}
              onClick={() => !on && chooseAgent(sessionId, hasHistory, agent.template)}>
              <img className="kbo-hav" src={agent.avatar} alt="" width={24} height={24} />{agent.name}
            </span>
          );
        })}
      </div>
    </div>
  );
}

/** Title, placeholder and suggestions of the welcome page for the chosen expert; Swarm's own for Jiuwen. */
export function welcomeFor(ctx: { agentTemplateName?: string }):
  { title?: string; placeholder?: string; suggestions?: string[] } | undefined {
  const agent = agentOf(ctx.agentTemplateName);
  if (!agent || agent.key === 'jiuwen') return undefined;
  return { title: `WorkSwarm ${agent.title}`, placeholder: agent.placeholder, suggestions: agent.suggestions };
}

/** The avatar in the task list for the experts of this plugin and for Jiuwen. */
export function sessionIcon(ctx: { agentTemplateName?: string }) {
  const agent = agentOf(ctx.agentTemplateName);
  return agent ? <img className="kbo-hav" src={agent.avatar} alt="" width={18} height={18} /> : undefined;
}
