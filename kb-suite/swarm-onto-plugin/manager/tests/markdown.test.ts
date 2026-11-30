import assert from 'node:assert/strict';
import { test } from 'node:test';
import { highlight, inline, listItem, parseMarkdown } from '../src/logic/markdown.ts';

const DOC = `---
id: demo-1
type: object
aliases: [别名甲, 别名乙]
---
# 标题

正文提到 [[对象甲]] 和 **重点**。

## 属性
| 属性 | 单位 |
|---|---|
| 量 | m³/h |

# 关联对象
- 甲 → 连到 → [[对象乙]]
- 说明：某规程（2025 修订）.pdf 第 3 页
- 资料.xlsx Sheet1!A2:F9`;

test('front matter, title, later "#" headings as sections, tables and lists', () => {
  const b = parseMarkdown(DOC);
  assert.deepEqual(b.map((x) => x.t), ['fm', 'h1', 'p', 'h2', 'table', 'h2', 'ul']);
  assert.deepEqual(b[0], { t: 'fm', items: [{ key: 'id', value: 'demo-1' }, { key: '类型', value: 'object' }, { key: '别名', value: '别名甲、别名乙' }] });
  const table = b[4];
  assert.ok(table.t === 'table' && table.rows.length === 1 && table.head.length === 2);
});

test('inline links, bold and code stay data, never HTML', () => {
  assert.deepEqual(inline('看 [[对象甲|别名]] 和 `x<y>`'), [
    { t: 'text', v: '看 ' }, { t: 'link', v: '对象甲' }, { t: 'text', v: ' 和 ' }, { t: 'code', v: 'x<y>' },
  ]);
});

test('list items that cite a document become a citation chip', () => {
  assert.deepEqual(listItem('说明：某规程（2025 修订）.pdf 第 3 页'), [{ t: 'text', v: '说明 ' }, { t: 'cite', file: '某规程（2025 修订）.pdf', loc: '第 3 页' }]);
  assert.deepEqual(listItem('资料.xlsx Sheet1!A2:F9'), [{ t: 'cite', file: '资料.xlsx', loc: 'Sheet1!A2:F9' }]);
  assert.equal(listItem('[[甲]]：scripts/a.py 计算')[0].t, 'link');
});

test('source highlighting: headings, links, front matter keys, python keywords and strings', () => {
  const md = highlight(DOC, 'md');
  assert.deepEqual(md[0], [{ cls: 'hc', text: '---' }]);
  assert.deepEqual(md[1][0], { cls: 'hc', text: 'id:' });
  assert.deepEqual(md[5], [{ cls: 'hh', text: '# 标题' }]);
  assert.ok(md[7].some((s) => s.cls === 'hk' && s.text === '[[对象甲]]'));
  const py = highlight('from x import y\ns = "a # b"  # note', 'py');
  assert.deepEqual(py[0].filter((s) => s.cls).map((s) => s.text), ['from', 'import']);
  assert.deepEqual(py[1].filter((s) => s.cls).map((s) => [s.cls, s.text]), [['hs', '"a # b"'], ['hc', '# note']]);
});
