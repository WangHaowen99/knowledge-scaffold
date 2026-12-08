// The part of Swarm's session store (src/stores/sessionStore.ts) that hostAdapter.ts uses.
export type AgentSelectionIntent = { kind: 'keep' } | { kind: 'clear' } | { kind: 'select'; id: string; runtimeTemplateId?: string };
export type AgentMode = 'agent' | 'team' | 'code' | string;

export interface SessionRuntime {
  mode: AgentMode;
  agentSelectionIntent: AgentSelectionIntent;
}

export interface SessionStoreState {
  runtimes: Record<string, SessionRuntime | undefined>;
  setMode: (sessionId: string, mode: AgentMode) => void;
  setAgentSelectionIntent: (sessionId: string, intent: AgentSelectionIntent) => void;
}

export declare const useSessionStore: {
  <T>(selector: (state: SessionStoreState) => T): T;
  getState(): SessionStoreState;
};
