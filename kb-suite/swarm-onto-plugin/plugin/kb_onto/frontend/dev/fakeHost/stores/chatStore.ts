import { createStore } from '../store';

interface State {
  activeSessionId: string | null;
  inputs: Record<string, string>;
  setInputValue(sessionId: string, value: string): void;
}

export const useChatStore = createStore<State>({
  activeSessionId: 'new',
  inputs: {},
  setInputValue(sessionId, value) {
    useChatStore.setState((s) => ({ inputs: { ...s.inputs, [sessionId]: value } }));
  },
});
