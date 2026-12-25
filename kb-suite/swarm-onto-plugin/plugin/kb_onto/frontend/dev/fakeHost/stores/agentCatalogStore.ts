import type { CatalogState } from '../../../types/host/stores/agentCatalogStore';
import { createStore } from '../store';

export const useAgentCatalogStore = createStore<CatalogState>({ catalog: null });
