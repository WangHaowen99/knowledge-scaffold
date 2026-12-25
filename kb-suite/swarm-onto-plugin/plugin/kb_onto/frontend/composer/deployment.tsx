// Only modeling/consumer package contexts depend on the optional ontology services.
import { useEffect, useSyncExternalStore } from 'react';
import { AGENT_SETTINGS_CHANGED, type AgentSettingsData } from '../AgentSettings';
import { pluginRequest } from '../hostAdapter';
import { agentOf, useAgentOf, isOntologyAgent } from '../agents';
import { beforeFirstMessage } from './context';
import { TaskInputChips, TaskInputToolbar, type ChipsProps, type ToolbarProps } from './Toolbar';

let enabled = false;
let pending: Promise<boolean> | undefined;
const listeners = new Set<() => void>();

function update(available: boolean): void {
  enabled = available;
  for (const listener of listeners) listener();
}

/** One deployment lookup shared by the toolbar, chips and first-message hook. */
export function composerAvailable(agentTemplateName?: string): Promise<boolean> {
  const agent = agentOf(agentTemplateName);
  if (!agent) return Promise.resolve(false);
  if (!isOntologyAgent(agent)) return Promise.resolve(true);
  if (!pending) {
    pending = pluginRequest<AgentSettingsData>('plugin.kb_onto.settings', {})
      .then((data) => { update(data.ontology_enabled === true); return enabled; })
      .catch(() => { update(false); return false; });
  }
  return pending.then(() => enabled);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const changed = (event: Event) => {
    const data = (event as CustomEvent<AgentSettingsData>).detail;
    if (data) update(data.ontology_enabled === true);
  };
  window.addEventListener(AGENT_SETTINGS_CHANGED, changed);
  return () => {
    listeners.delete(listener);
    window.removeEventListener(AGENT_SETTINGS_CHANGED, changed);
  };
}

function useComposerAvailable(agentTemplateName?: string): boolean {
  useEffect(() => { void composerAvailable(agentTemplateName); }, [agentTemplateName]);
  const ontologyEnabled = useSyncExternalStore(subscribe, () => enabled, () => enabled);
  const agent = useAgentOf(agentTemplateName);
  return Boolean(agent && (!isOntologyAgent(agent) || ontologyEnabled));
}

export function DeploymentToolbar(props: ToolbarProps) {
  return useComposerAvailable(props.agentTemplateName) ? <TaskInputToolbar {...props} /> : null;
}

export function DeploymentChips(props: ChipsProps) {
  return useComposerAvailable(props.agentTemplateName) ? <TaskInputChips {...props} /> : null;
}

export async function deploymentBeforeFirstMessage(ctx: { sessionId: string; agentTemplateName?: string }): Promise<void> {
  if (await composerAvailable(ctx.agentTemplateName)) await beforeFirstMessage(ctx);
}
