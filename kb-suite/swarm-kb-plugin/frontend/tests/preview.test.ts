// Synthetic file names and text only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  bboxStyle, blobType, canLocate, findPassage, focusOf, focusView, linesOf, matchesCitation, nextTextOffset, pagesAround, passageBoxes, previewKind, rangeCalls, textWindow,
  TEXT_STEP_BYTES, withoutInlineImages,
} from '../src/preview.ts';

test('pictures held as base64 show as a placeholder on the same line', () => {
  const picture = `![](data:image/jpeg;base64,${'QUJD'.repeat(20000)})`;
  const text = `合成标题\n\n${picture}\n\n![流程图](${picture.slice(4)}\n图片里的文字 SYN-IMG-3300`;
  const shown = withoutInlineImages(text);
  assert.equal(shown, '合成标题\n\n[图片]\n\n[图片：流程图]\n图片里的文字 SYN-IMG-3300');
  assert.equal(shown.split('\n').length, text.split('\n').length);
  assert.equal(withoutInlineImages('![](images/a.jpg)'), '![](images/a.jpg)');
});

test('the kind of preview comes from the extension, then the content type', () => {
  assert.equal(previewKind('PDF'), 'pdf');
  assert.equal(previewKind('docx'), 'docx');
  assert.equal(previewKind('mov'), 'video');
  assert.equal(previewKind('m4a'), 'audio');
  assert.equal(previewKind('', 'image/png; charset=binary'), 'image');
  assert.equal(previewKind('bin', 'application/pdf'), 'pdf');
  assert.equal(previewKind('doc'), 'none');
  assert.equal(previewKind('ppt'), 'none');
  assert.equal(previewKind('xlsm'), 'none');
});

test('Office and text originals have their own previews, as in DA', () => {
  assert.equal(previewKind('pptx'), 'pptx');
  assert.equal(previewKind('XLSX'), 'sheet');
  assert.equal(previewKind('xls'), 'sheet');
  assert.equal(previewKind('csv'), 'csv');
  assert.equal(previewKind('htm'), 'html');
  assert.equal(previewKind('md', 'text/markdown'), 'text');
  assert.equal(previewKind('markdown'), 'text');
  assert.equal(previewKind('txt'), 'text');
  assert.equal(previewKind('', 'text/csv'), 'csv');
  assert.equal(blobType('pptx', null), 'application/vnd.openxmlformats-officedocument.presentationml.presentation');
});

test('text is read 256 KB at a time until the end of the file', () => {
  assert.equal(nextTextOffset(0, TEXT_STEP_BYTES, 600_000), TEXT_STEP_BYTES);
  assert.equal(nextTextOffset(2 * TEXT_STEP_BYTES, 600_000 - 2 * TEXT_STEP_BYTES, 600_000), null);
  // a backend that does not say the size: a short read is the end
  assert.equal(nextTextOffset(0, TEXT_STEP_BYTES, null), TEXT_STEP_BYTES);
  assert.equal(nextTextOffset(TEXT_STEP_BYTES, 10, null), null);
});

test('a blob gets a real MIME type when the backend only says octet-stream', () => {
  assert.equal(blobType('mp4', 'application/octet-stream'), 'video/mp4');
  assert.equal(blobType('mp4', 'video/webm'), 'video/webm');
  assert.equal(blobType('xyz', null), 'application/octet-stream');
});

test('ranges are cut into calls of at most the given size', () => {
  assert.deepEqual(rangeCalls(0, 20, 8), [
    { offset: 0, length: 8 },
    { offset: 8, length: 8 },
    { offset: 16, length: 4 },
  ]);
  assert.deepEqual(rangeCalls(5, 5, 8), []);
});

test('a bbox in PDF points maps to a CSS box at the page scale, whichever corner comes first', () => {
  const page = { width: 1224, height: 1584 };
  assert.deepEqual(bboxStyle([72, 140.5, 520, 188], 2, page), { left: 144, top: 281, width: 896, height: 95 });
  assert.deepEqual(bboxStyle([520, 188, 72, 140.5], 1, page)?.left, 72);
  assert.equal(bboxStyle([1, 2, 3], 1, page), null);
  assert.equal(bboxStyle(null, 1, page), null);
});

test('a bbox in fractions of the page maps to a CSS box on the drawn page', () => {
  const box = bboxStyle([0.1, 0.25, 0.6, 0.5], 1.5, { width: 900, height: 1200 });
  assert.ok(box);
  assert.deepEqual(
    [box.left, box.top, box.width, box.height].map((v) => Math.round(v * 1000) / 1000),
    [90, 300, 450, 300],
  );
  // a box at the page's top-left corner in points is still points once any value is past 1
  assert.deepEqual(bboxStyle([0, 0, 2, 1], 2, { width: 900, height: 1200 }), { left: 0, top: 0, width: 4, height: 2 });
});

test('evidence becomes a focus: first page with its box, media time, and the line range', () => {
  const focus = focusOf({
    locators: [{ line_start: 12, line_end: 14 }, { page: 3, bbox: [1, 2, 3, 4] }, { page: 4 }, { time_start: 61.5 }],
    text: '  合成段落  ',
  });
  assert.deepEqual(focus, { lineStart: 12, lineEnd: 14, page: 3, bbox: [1, 2, 3, 4], time: 61.5, text: '合成段落' });
  assert.deepEqual(focusOf({ locators: [], line_start: 7 }), { lineStart: 7, lineEnd: undefined });
  assert.deepEqual(focusOf({}), {});
});

test('the original file is shown only where it can show the focus', () => {
  assert.equal(focusView({ page: 2 }, 'pdf', true), 'file');
  assert.equal(focusView({ page: 2 }, 'pdf', false), 'content');
  assert.equal(focusView({ page: 2 }, 'docx', true), 'content');
  assert.equal(focusView({ time: 3 }, 'video', true), 'file');
  assert.equal(focusView({ lineStart: 3 }, 'pdf', true), 'content');
});

test('a passage is found across line breaks and extra spaces', () => {
  const text = '# 标题\n\n第一段文字。\n第二段  文字，\n跨行继续。\n';
  assert.deepEqual(linesOf(text, '第二段 文字， 跨行继续。'), { from: 4, to: 5 });
  assert.deepEqual(linesOf(text, '第一段文字。'), { from: 3, to: 3 });
  assert.equal(linesOf(text, '不存在的句子'), null);
  assert.equal(linesOf(text, '   '), null);
});

test('a quote that is a note around the words is found by its clauses', () => {
  const text = '# 第三章\n\n第 3 条　超标率超过 1% 的，值守人员应立即报告中心并记录用量。\n第 4 条　其他。\n';
  // the note in front («第 3 条，») and the brackets are not in the text; the clauses are
  assert.deepEqual(linesOf(text, '（第 3 条，超标率超过 1% 的，值守人员应立即报告中心并记录用量）'), { from: 3, to: 3 });
  // abridged with an ellipsis, full-width digits
  assert.deepEqual(linesOf(text, '超标率超过 １% 的……记录用量'), { from: 3, to: 3 });
  // one short clause that happens to occur is not enough
  assert.equal(linesOf(text, '（第 9 章，中心值班表另行规定，报告中心）'), null);
});

test('a passage across pieces comes back as a stretch of each piece', () => {
  const pieces = ['4.2 甲项控制', '甲网', '小', '时超标率超过循环量的 1% 时，值守员应在 15 分钟内报告', '中心，说明情况。'];
  const spans = findPassage(pieces, '（第四章 4.2 条，甲网小时超标率超过循环量的 1% 时，值守员应在 15 分钟内报告中心）');
  assert.deepEqual(spans, [
    { piece: 1, from: 0, to: 2 },
    { piece: 2, from: 0, to: 1 },
    { piece: 3, from: 0, to: pieces[3].length },
    { piece: 4, from: 0, to: 2 },
  ]);
  assert.equal(findPassage(pieces, '完全无关的一句话'), null);
});

test('a passage on a PDF page becomes one box per line, in points from the top-left', () => {
  // page 800 points high, 10-point text; viewport at scale 1 flips y
  const viewport = [1, 0, 0, -1, 0, 800];
  const run = (str: string, x: number, y: number) => ({ str, transform: [10, 0, 0, 10, x, y], width: str.length * 10 });
  const runs = [run('标题行', 50, 700), run('前文甲乙丙', 50, 680), run('丁戊己庚', 100, 680), run('辛壬癸。', 50, 665)];
  const boxes = passageBoxes(runs, viewport, '丙丁戊己庚辛壬');
  assert.ok(boxes);
  assert.equal(boxes.length, 2);
  const round = (b: number[]) => b.map((v) => Math.round(v * 10) / 10);
  // line 1: from 丙 (x 90) to the end of 庚 (x 140); baseline 120 from the top
  assert.deepEqual(round(boxes[0]), [90, 111.2, 140, 121.8]);
  // line 2: 辛壬 (x 50–70)
  assert.deepEqual(round(boxes[1]), [50, 126.2, 70, 136.8]);
  assert.equal(passageBoxes(runs, viewport, '不在这一页的话'), null);
  // rotated text is left out
  assert.equal(passageBoxes([{ str: '丙丁戊己', transform: [0, 10, -10, 0, 50, 50], width: 40 }], viewport, '丙丁戊己'), null);
});

test('a passage is looked for on its page, then the pages next to it', () => {
  assert.deepEqual(pagesAround(12, 20), [12, 13, 11]);
  assert.deepEqual(pagesAround(1, 1), [1]);
  assert.deepEqual(pagesAround(undefined, 5), []);
  assert.deepEqual(pagesAround(9, 5), []);
});

test('a long text is windowed around the line to show, at line boundaries', () => {
  const lines = Array.from({ length: 1000 }, (_, i) => `line ${i + 1}`);
  const text = lines.join('\n');
  assert.deepEqual(textWindow('short', 100), { text: 'short', firstLine: 1, truncated: false });
  const head = textWindow(text, 200);
  assert.equal(head.firstLine, 1);
  assert.ok(head.text.length <= 200 && !head.text.endsWith('\n'));
  const around = textWindow(text, 300, 700);
  assert.ok(around.firstLine < 700 && around.firstLine > 650);
  const shown = around.text.split('\n');
  assert.equal(shown[0], `line ${around.firstLine}`);
  assert.ok(shown.includes('line 700'));
});

test('a hit or chunk can be located by its anchor, or by a page or line of its own', () => {
  assert.equal(canLocate('d1:paragraph:0', {}), true);
  assert.equal(canLocate(null, { locators: [{ page: 1, bbox: [0.1, 0.1, 0.5, 0.2] }] }), true);
  assert.equal(canLocate(null, { line_start: 4 }), true);
  assert.equal(canLocate(null, { locators: [] }), false);
  assert.equal(canLocate(undefined, { locators: [{ page: 0 }] }), false);
});

test('citation locations are valid only on their original document and active build', () => {
  const doc = { id: 'ojw_doc', kb_id: 'ojw_kb', version_id: 'v1', build_id: 'b1' };
  const citation = { kb: doc.kb_id, doc: doc.id, version: 'v1', build: 'b1' };
  assert.equal(matchesCitation(doc, citation), true);
  for (const fields of [{ id: 'ojw_b' }, { kb_id: 'ojw_c' }, { version_id: 'v2' },
    { build_id: 'b2' }, { version_id: null }, { build_id: undefined }]) {
    assert.equal(matchesCitation({ ...doc, ...fields }, citation), false);
  }
});
