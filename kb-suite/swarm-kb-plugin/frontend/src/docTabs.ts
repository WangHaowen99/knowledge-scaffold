// The tabs of a document's detail; pure, so node tests load it directly.

export type DocView = 'summary' | 'content' | 'file' | 'chunks' | 'info' | `view:${string}`;

/** A backend's own names for the summary and text tabs (contract section 9.3, `tab_labels`). */
export interface TabLabels {
  summary?: string;
  content?: string;
}

export interface DocTabsInput {
  /** the detail card beside the file list, as opposed to the older side drawer */
  card: boolean;
  showsFile: boolean;
  chunkCount?: number | null;
  labels?: TabLabels | null;
  /** the document views the backend declares */
  views: { id: string; label: string }[];
}

/** The detail's tabs in order; the backend's document views sit between the summary and the text. */
export function docTabs({ card, showsFile, chunkCount, labels, views }: DocTabsInput): { key: DocView; label: string }[] {
  const summary = { key: 'summary' as const, label: labels?.summary || '摘要' };
  const derived = views.map((v) => ({ key: `view:${v.id}` as const, label: v.label }));
  const content = { key: 'content' as const, label: labels?.content || '正文' };
  const file = showsFile ? [{ key: 'file' as const, label: '原文' }] : [];
  const info = { key: 'info' as const, label: '解析信息' };
  if (card) {
    const chunks = { key: 'chunks' as const, label: chunkCount ? `分块 ${chunkCount}` : '分块' };
    return [...file, chunks, summary, ...derived, content, info];
  }
  return [summary, ...derived, content, ...file, { key: 'chunks', label: '分块' }, info];
}
