// Synthetic documents and model errors only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { documentErrors, failureSummary } from '../src/documentErrors.ts';

const ready = { id: 'demo', title: '示例', parse_status: 'completed', error_message: null, summary_status: 'completed' };
const parse = { ...ready, id: 'demo_a', parse_status: 'failed', error_message: ' ' };
const summary = { ...ready, id: 'demo_b', summary_status: 'failed', summary_error: 'Chat 429\n请求过于频繁' };

test('count each failed stage on the loaded page and link the first specific reason to its document', () => {
  assert.equal(failureSummary([]), null);
  assert.equal(failureSummary([{ ...ready, error_message: '旧错误' }]), null);
  assert.deepEqual(failureSummary([ready, parse, summary]), {
    parseCount: 1, summaryCount: 1, example: summary, message: summary.summary_error,
  });
  const both = { ...summary, parse_status: 'failed', error_message: 'Embedding 401' };
  assert.deepEqual(failureSummary([both, parse]), {
    parseCount: 2, summaryCount: 1, example: both, message: both.error_message,
  });
  assert.deepEqual(documentErrors(both, 'detail'), { parse: 'Embedding 401', summary: '摘要生成失败：' + summary.summary_error });
  assert.match(failureSummary([parse])!.message, /检查模型配置/);
});

test('missing and blank reasons have stage-specific list and detail guidance', () => {
  for (const reason of [null, '', '  \n']) {
    const doc = { ...parse, error_message: reason, summary_status: 'failed', summary_error: reason };
    assert.deepEqual(documentErrors(doc, 'list'), {
      parse: '文档解析或向量化失败，请检查向量模型配置或重新解析',
      summary: '摘要生成失败，请检查对话/摘要模型配置或重新解析',
    });
    assert.deepEqual(documentErrors(doc, 'detail'), {
      parse: '文档解析或向量化失败，请检查向量模型配置后重试。',
      summary: '摘要生成失败，请检查对话/摘要模型配置后重新解析。',
    });
  }
  assert.deepEqual(documentErrors(ready, 'list'), { parse: null, summary: null });
  assert.deepEqual(documentErrors(summary, 'list'), { parse: null, summary: '摘要失败：' + summary.summary_error });
});
