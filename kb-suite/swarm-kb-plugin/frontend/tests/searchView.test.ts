// Synthetic snippets and counts only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileTag, funnelOf, plainSnippet, queryTerms, scoreText, searchNotice, termRanges, traceNote, wikiMeta } from '../src/searchView.ts';

test('the funnel keeps the recalls that found something and hides 重排过阈值 without a rerank', () => {
  const counts = { vector: 40, keyword: 26, question_vector: 0, wiki_vector: 6, fused: 52, after_rerank: 8, selected: 0, returned: 5 };
  const reranked = funnelOf({ counts, reranked: true });
  assert.deepEqual(reranked.recall.map((s) => s.key), ['vector', 'keyword', 'wiki_vector']);
  assert.deepEqual(reranked.steps.map((s) => `${s.label} ${s.count}`), ['融合后 52', '重排过阈值 8', '返回 5']);
  assert.deepEqual(funnelOf({ counts, reranked: false }).steps.map((s) => s.key), ['fused', 'returned']);
  // the design's funnel: no 入选
  assert.deepEqual(funnelOf({ counts: { fused: 0, selected: 3, returned: 0 }, reranked: false }).steps.map((s) => s.key), ['fused', 'returned']);
  assert.deepEqual(funnelOf({ counts: {}, reranked: true }), { recall: [], steps: [] });
});

test('the type tag comes from the file name', () => {
  assert.equal(fileTag('运行规程/一次网调度规程.pdf'), 'PDF');
  assert.equal(fileTag('失水补水管理规定.DOCX'), 'DOCX');
  assert.equal(fileTag('参数表.xlsx '), 'XLSX');
  assert.equal(fileTag('说明'), '');
  assert.equal(fileTag(null), '');
});

test('the four scores are joined with two decimals', () => {
  assert.equal(
    scoreText({ relevance: 0.9167, scores: { vector: 0.81, keyword: null, rerank: 0.925, base: 0.1 } }),
    '相关度 0.92 · 向量 0.81 · 关键词 — · 重排 0.93',
  );
  assert.equal(scoreText({ relevance: null }), '相关度 — · 向量 — · 关键词 — · 重排 —');
});

test('a snippet loses its Markdown marks and blank lines', () => {
  const md = '## 一、标准概况\n\n- 标准编号：EX-0001\n* **发布**日期：2025\n> 引用一句\n\n---\n`代码` 与 ~~删除~~ 和 *强调*';
  assert.equal(plainSnippet(md).text, '一、标准概况\n标准编号：EX-0001\n发布日期：2025\n引用一句\n代码 与 删除 和 强调');
  assert.equal(plainSnippet('[说明](https://example.com/a) 和 ![图](a.png)').text, '说明 和 图');
  assert.equal(plainSnippet('| 级别 | 处置 |\n| --- | :---: |\n| 正常 | 记录 |').text, '级别 | 处置\n正常 | 记录');
});

test('plain text stays as it is', () => {
  const text = 'A04_储能电池 2*3*4 = 24；4.2 失水量控制\n1. 第一步';
  assert.deepEqual(plainSnippet(text), { text, core: null });
});

test('the core range follows its characters', () => {
  const md = '# 标题\n正文**超过 1% 时上报**结尾';
  const a = md.indexOf('**超过');
  const b = md.indexOf('结尾');
  const out = plainSnippet(md, [a, b]);
  assert.equal(out.text, '标题\n正文超过 1% 时上报结尾');
  assert.equal(out.text.slice(...out.core!), '超过 1% 时上报');
  assert.equal(plainSnippet('\n\n## 标题', [0, 4]).core, null);
});

test('a trace with only some counts shows only those stages', () => {
  const weknora = funnelOf({ counts: { vector: 12, keyword: 9, returned: 5 }, reranked: true });
  assert.deepEqual(weknora.recall.map((s) => s.key), ['vector', 'keyword']);
  assert.deepEqual(weknora.steps.map((s) => s.key), ['returned']);
  const onlyRerank = funnelOf({ counts: { after_rerank: 4, selected: 3 }, reranked: true });
  assert.deepEqual(onlyRerank.recall, []);
  assert.deepEqual(onlyRerank.steps.map((s) => `${s.label} ${s.count}`), ['重排过阈值 4']);
  // the design shows four recall routes: the question and Wiki keyword legs are not listed
  assert.deepEqual(funnelOf({ counts: { fused: 7, question_keyword: 2, wiki_keyword: 3 }, reranked: false }).recall, []);
  assert.deepEqual(funnelOf({ counts: { vector: Number.NaN, keyword: null as unknown as number, fused: Number.NaN, returned: 2 }, reranked: false }), {
    recall: [],
    steps: [{ key: 'returned', label: '返回', count: 2 }],
  });
});

test("DA's level and Wiki recalls follow the known ones; unknown keys stay hidden", () => {
  const da = funnelOf({ counts: { L0: 3, L1: 0, L2: 11, wiki: 2, vector: 5, chunks_seen: 40, fused: 14, selected: 6, returned: 5 }, reranked: false });
  assert.deepEqual(da.recall.map((s) => `${s.label} ${s.count}`), ['向量召回 5', '摘要召回 3', '全文召回 11', 'Wiki 召回 2']);
  assert.deepEqual(da.steps.map((s) => s.key), ['fused', 'returned']);
  assert.deepEqual(funnelOf({ counts: { L1: 4 }, reranked: false }).recall.map((s) => s.label), ['概览召回']);
});

test('the note after the funnel leaves out what the backend did not give', () => {
  const text = (t: Parameters<typeof traceNote>[0]) => traceNote(t).map((p) => p.text).join(' · ');
  assert.equal(text({ reranked: true, variants: ['失水率 上报', '失水率'], elapsed_ms: 385.6 }), '已重排 · 扩展查询 2 个 · 386 ms');
  assert.equal(traceNote({ reranked: true, variants: ['甲', '乙'] })[1].title, '甲 / 乙');
  assert.equal(text({ reranked: false }), '未重排');
  assert.equal(text({ reranked: false, variants: [], elapsed_ms: 12 }), '未重排 · 12 ms');
  assert.equal(text({ reranked: true, elapsed_ms: Number.NaN }), '已重排');
});

test('the Wiki meta line names the type and the source count', () => {
  assert.equal(wikiMeta('concept', 4), 'Wiki · 概念 · 整理自 4 篇文档');
  assert.equal(wikiMeta('entity', 0), 'Wiki · 实体');
  assert.equal(wikiMeta(undefined, 2), 'Wiki · 整理自 2 篇文档');
});

test('query terms: words, numbers and the parts of CJK runs, longest first, without question words', () => {
  const terms = queryTerms('一次网失水率超过多少要报调度？');
  assert.equal(terms[0], '一次网失水率超过多少要报调度');
  for (const t of ['一次网失水率超过', '一次网', '失水率', '超过', '调度', '报调度']) assert.ok(terms.includes(t), t);
  for (const t of ['多少', '少要', '率超过多']) assert.ok(!terms.includes(t), t);
  assert.ok(terms.every((t, i) => i === 0 || terms[i - 1].length >= t.length));

  const latin = queryTerms('What is the PCS efficiency of Example-Box 2025, v2?');
  for (const t of ['efficiency', 'Example-Box', 'Example', 'Box', '2025', 'PCS', 'v2']) assert.ok(latin.includes(t), t);
  for (const t of ['What', 'is', 'the', 'of']) assert.ok(!latin.includes(t), t);

  const particle = queryTerms('储能的电池');
  for (const t of ['储能的电池', '储能', '电池']) assert.ok(particle.includes(t), t);
  for (const t of ['储能的', '的电池', '的电']) assert.ok(!particle.includes(t), t);
  assert.deepEqual(queryTerms('a 的 ? 1'), []);
  assert.ok(queryTerms('甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥'.repeat(3)).length <= 200);
});

test('term ranges: longest first, no overlaps, whole words for Latin terms, capped', () => {
  const text = '一次网小时失水率超过循环水量的 1% 时，值班员应报告调度中心。';
  const ranges = termRanges(text, queryTerms('一次网失水率超过多少要报调度？'));
  assert.deepEqual(ranges.map(([a, b]) => text.slice(a, b)), ['一次网', '失水率超过', '调度']);

  assert.deepEqual(termRanges('PCS efficiency; pcs-2 and PCSX', ['pcs']).length, 2);
  assert.deepEqual(termRanges('甲乙甲乙甲乙', ['甲乙甲乙', '甲乙']), [[0, 4], [4, 6]]);
  assert.deepEqual(termRanges('abcabc abc', ['abc']), [[7, 10]]);
  assert.equal(termRanges('调度 调度 调度 调度', ['调度'], 3).length, 3);
  assert.deepEqual(termRanges('没有命中的句子', ['调度']), []);
});

test('the WeKnora adapter exact-identifier count shows as a recall step', () => {
  const f = funnelOf({ counts: { selected: 6, exact: 2, returned: 5 }, reranked: false });
  assert.deepEqual(f.recall.map((s) => s.label), ['编号命中']);
});

test('a search failure takes precedence over warnings and a retry hides old feedback', () => {
  const error = '向量检索模型调用失败：401 unauthorized\n请检查模型配置。';
  const warnings = ['向量检索暂不可用', '仅返回关键词命中'];
  assert.equal(searchNotice(true, error, warnings), null);
  assert.deepEqual(searchNotice(false, error, warnings), { kind: 'error', text: error });
  assert.deepEqual(searchNotice(false, null, warnings), { kind: 'warning', text: warnings.join('\n') });
  assert.equal(searchNotice(false, null, []), null);
});
