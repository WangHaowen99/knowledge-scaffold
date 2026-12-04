// Preview stand-in for Swarm's session store: the agent mode and expert choice per session.
import { createStore } from '../store';

export type AgentSelectionIntent = { kind: 'keep' } | { kind: 'clear' } | { kind: 'select'; id: string; runtimeTemplateId?: string };
interface Runtime { mode: string; agentSelectionIntent: AgentSelectionIntent }
interface State {
  runtimes: Record<string, Runtime | undefined>;
  setMode(sessionId: string, mode: string): void;
  setAgentSelectionIntent(sessionId: string, intent: AgentSelectionIntent): void;
}

const blank: Runtime = { mode: 'agent', agentSelectionIntent: { kind: 'keep' } };

export const useSessionStore = createStore<State>({
  runtimes: {},
  setMode(sessionId, mode) {
    useSessionStore.setState((s) => ({ runtimes: { ...s.runtimes, [sessionId]: { ...(s.runtimes[sessionId] || blank), mode } } }));
  },
  setAgentSelectionIntent(sessionId, intent) {
    useSessionStore.setState((s) => ({
      runtimes: { ...s.runtimes, [sessionId]: { ...(s.runtimes[sessionId] || blank), agentSelectionIntent: intent } },
    }));
  },
});
