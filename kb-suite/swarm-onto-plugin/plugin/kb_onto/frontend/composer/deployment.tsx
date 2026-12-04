// Composer picks are stored by onto-hub; partial deployments keep the host composer unchanged.
import { useEffect, useSyncExternalStore } from 'react';
import { AGENT_SETTINGS_CHANGED, type AgentSettingsData } from '../AgentSettings';
import { pluginRequest } from '../hostAdapter';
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
export function composerAvailable(): Promise<boolean> {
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

function useComposerAvailable(): boolean {
  useEffect(() => { void composerAvailable(); }, []);
  return useSyncExternalStore(subscribe, () => enabled, () => enabled);
}

export function DeploymentToolbar(props: ToolbarProps) {
  return useComposerAvailable() ? <TaskInputToolbar {...props} /> : null;
}

export function DeploymentChips(props: ChipsProps) {
  return useComposerAvailable() ? <TaskInputChips {...props} /> : null;
}

export async function deploymentBeforeFirstMessage(ctx: { sessionId: string; agentTemplateName?: string }): Promise<void> {
  if (await composerAvailable()) await beforeFirstMessage(ctx);
}
