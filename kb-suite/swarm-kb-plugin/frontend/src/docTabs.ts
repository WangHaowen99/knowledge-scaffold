// The tabs of a document's detail; pure, so node tests load it directly.

export type DocView = 'summary' | 'content' | 'file' | 'chunks' | 'info' | `view:${string}`;

/** A backend's own names for the summary, text and original tabs (contract section 9.3, `tab_labels`). */
export interface TabLabels {
  summary?: string;
  content?: string;
  file?: string;
}

export interface DocTabsInput {
  /** the detail card beside the file list, as opposed to the older side drawer */
  card: boolean;
  showsFile: boolean;
  chunkCount?: number | null;
  labels?: TabLabels | null;
  /** the document views the backend declares (those with a slot show inside another tab) */
  views: { id: string; label: string; slot?: string; after?: string }[];
  /** names a view gave itself for this document (contract 9.3, renderer text) */
  viewLabels?: Record<string, string | null>;
  /** tabs the backend does not show (contract 9.3 hide_tabs): chunks, info */
  hidden?: string[];
}

/** The detail's tabs in order; the backend's document views sit between the summary and the text. */
export function docTabs(input: DocTabsInput): { key: DocView; label: string }[] {
  const hidden = new Set(input.hidden ?? []);
  return allTabs(input).filter((t) => !hidden.has(t.key));
}

function allTabs({ card, showsFile, chunkCount, labels, views, viewLabels }: DocTabsInput): { key: DocView; label: string }[] {
  const summary = { key: 'summary' as const, label: labels?.summary || '摘要' };
  const tab = (v: { id: string; label: string }) => ({ key: `view:${v.id}` as const, label: viewLabels?.[v.id] || v.label });
  const before = views.filter((v) => !v.slot && v.after !== 'content').map(tab);
  const after = views.filter((v) => !v.slot && v.after === 'content').map(tab);
  const content = { key: 'content' as const, label: labels?.content || '正文' };
  const file = showsFile ? [{ key: 'file' as const, label: labels?.file || '原文' }] : [];
  const info = { key: 'info' as const, label: '解析信息' };
  if (card) {
    const chunks = { key: 'chunks' as const, label: chunkCount ? `分块 ${chunkCount}` : '分块' };
    return [...file, chunks, summary, ...before, content, ...after, info];
  }
  return [summary, ...before, content, ...after, ...file, { key: 'chunks', label: '分块' }, info];
}
