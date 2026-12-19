import type { DocumentItem } from './types';

type FailureFields = Pick<DocumentItem, 'parse_status' | 'error_message' | 'summary_status' | 'summary_error'>;

export function documentErrors(doc: FailureFields, view: 'list' | 'detail') {
  const detail = view === 'detail';
  const parseFallback = detail
    ? '文档解析或向量化失败，请检查向量模型配置后重试。'
    : '文档解析或向量化失败，请检查向量模型配置或重新解析';
  const summaryFallback = detail
    ? '摘要生成失败，请检查对话/摘要模型配置后重新解析。'
    : '摘要生成失败，请检查对话/摘要模型配置或重新解析';
  const summary = doc.summary_error?.trim();
  const summaryText = summary ? (detail ? '摘要生成失败：' : '摘要失败：') + summary : summaryFallback;
  return {
    parse: doc.parse_status === 'failed' ? doc.error_message?.trim() || parseFallback : null,
    summary: doc.summary_status === 'failed' ? summaryText : null,
  };
}

type ListedDocument = FailureFields & Pick<DocumentItem, 'id' | 'title'>;

export function failureSummary(docs: ListedDocument[]) {
  let parseCount = 0;
  let summaryCount = 0;
  let example: ListedDocument | undefined;
  let message = '';
  for (const doc of docs) {
    const parse = doc.parse_status === 'failed';
    const summary = doc.summary_status === 'failed';
    if (!parse && !summary) continue;
    if (parse) parseCount++;
    if (summary) summaryCount++;
    // Prefer the first supplied reason, keeping its document as the detail target.
    if (!message) {
      const reason = (parse && doc.error_message?.trim()) || (summary && doc.summary_error?.trim());
      if (!example || reason) example = doc;
      if (reason) message = reason;
    }
  }
  return example ? { parseCount, summaryCount, example, message: message || '请检查模型配置或重新解析。' } : null;
}
