// The part of Swarm's chat store (src/stores/chatStore.ts) that hostAdapter.ts uses.
export interface ChatStoreState {
  activeSessionId: string | null;
  /** the composer's text of a session (shown by the composer on a session switch or a `chat-input-sync` event) */
  setInputValue: (sessionId: string, value: string) => void;
}

export declare const useChatStore: {
  <T>(selector: (state: ChatStoreState) => T): T;
  getState(): ChatStoreState;
};
