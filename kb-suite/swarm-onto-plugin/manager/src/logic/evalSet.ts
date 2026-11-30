// Reading an evaluation question set from a JSON file (the evaluation service's
// format): either an array of cases or `{cases: [...]}`, each case
// `{question, reference?, execution_mode?}`. The file is user input, so every
// field is checked and copied, nothing else is passed on.

import type { EvalCase } from '../api/types.ts';

export const MAX_SET_BYTES = 2 * 1024 * 1024;
export const MAX_CASES = 2000;

export type EvalSetResult = { ok: true; cases: EvalCase[] } | { ok: false; error: string };

function readCase(raw: unknown, index: number): EvalCase | string {
  if (!raw || typeof raw !== 'object') return `第 ${index + 1} 题不是对象`;
  const c = raw as Record<string, unknown>;
  const question = typeof c.question === 'string' ? c.question.trim() : '';
  if (!question) return `第 ${index + 1} 题缺少 question`;
  const out: EvalCase = { question };
  if (c.reference != null) {
    if (typeof c.reference !== 'string') return `第 ${index + 1} 题的 reference 不是文本`;
    out.reference = c.reference;
  }
  if (c.execution_mode != null) {
    if (typeof c.execution_mode !== 'string') return `第 ${index + 1} 题的 execution_mode 不是文本`;
    out.execution_mode = c.execution_mode;
  }
  return out;
}

export function parseEvalSet(text: string): EvalSetResult {
  if (text.length > MAX_SET_BYTES) return { ok: false, error: '文件超过 2 MB' };
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return { ok: false, error: '不是合法的 JSON' };
  }
  const list = Array.isArray(data) ? data : (data as { cases?: unknown } | null)?.cases;
  if (!Array.isArray(list)) return { ok: false, error: '要么是题目数组，要么是 {cases: [...]}' };
  if (!list.length) return { ok: false, error: '题集是空的' };
  if (list.length > MAX_CASES) return { ok: false, error: `最多 ${MAX_CASES} 题` };
  const cases: EvalCase[] = [];
  for (let i = 0; i < list.length; i += 1) {
    const c = readCase(list[i], i);
    if (typeof c === 'string') return { ok: false, error: c };
    cases.push(c);
  }
  return { ok: true, cases };
}
