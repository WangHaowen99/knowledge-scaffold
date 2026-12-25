export interface CatalogState {
  catalog: { id: string; runtimePackageName?: string; runtime?: { provider_name: string } }[] | null;
}

export declare const useAgentCatalogStore: {
  <T>(selector: (state: CatalogState) => T): T;
  getState(): CatalogState;
};
