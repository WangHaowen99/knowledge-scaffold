import type { DocumentItem } from './types';

type Page = { items: DocumentItem[]; total: number };

export function documentListKey(kb: string, folder: string, query: string, status: string, levelOnly: boolean) {
  return JSON.stringify([kb, folder, query.trim(), status, levelOnly]);
}

/** Owned by one mounted knowledge workspace. A tab switch can reuse its last successful list. */
export class DocumentListCache {
  private pages = new Map<string, Page>();

  get(key: string) { return this.pages.get(key); }

  set(key: string, page: Page) {
    this.pages.delete(key);
    this.pages.set(key, page);
    if (this.pages.size > 32) this.pages.delete(this.pages.keys().next().value!);
  }

  forget(key: string) { this.pages.delete(key); }

  removeDocument(id: string) {
    for (const [key, page] of this.pages) {
      const items = page.items.filter((doc) => doc.id !== id);
      if (items.length !== page.items.length) {
        this.pages.set(key, { items, total: Math.max(0, page.total - page.items.length + items.length) });
      }
    }
  }
}
