import { createStore } from '../store';

export const useChatStore = createStore<{ activeSessionId: string | null }>({ activeSessionId: 'new' });
