import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseEvalSet } from '../src/logic/evalSet.ts';

test('both the bare array and {cases} are accepted, extra fields are dropped', () => {
  const a = parseEvalSet(JSON.stringify([{ question: ' 题一 ', reference: '答一', extra: 1 }]));
  assert.deepEqual(a, { ok: true, cases: [{ question: '题一', reference: '答一' }] });
  const b = parseEvalSet(JSON.stringify({ cases: [{ question: '题二', execution_mode: 'agent' }] }));
  assert.deepEqual(b, { ok: true, cases: [{ question: '题二', execution_mode: 'agent' }] });
});

test('bad files are refused with a reason', () => {
  assert.equal(parseEvalSet('{').ok, false);
  assert.equal(parseEvalSet('{"x": 1}').ok, false);
  assert.equal(parseEvalSet('[]').ok, false);
  const r = parseEvalSet(JSON.stringify([{ question: '好' }, { reference: '缺题目' }]));
  assert.deepEqual(r, { ok: false, error: '第 2 题缺少 question' });
  assert.equal(parseEvalSet(JSON.stringify([{ question: 'q', reference: 3 }])).ok, false);
});
