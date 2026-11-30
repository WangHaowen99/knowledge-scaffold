// The part of Swarm's chat store (src/stores/chatStore.ts) that hostAdapter.ts uses.
export interface ChatStoreState {
  activeSessionId: string | null;
}

export declare const useChatStore: {
  <T>(selector: (state: ChatStoreState) => T): T;
  getState(): ChatStoreState;
};
