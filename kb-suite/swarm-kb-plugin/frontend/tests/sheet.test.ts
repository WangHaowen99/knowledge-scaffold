// Synthetic workbooks only, built with SheetJS itself.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { utils, write } from 'xlsx';
import { SHEET_COLS, SHEET_ROWS, cellAddress, mergeAt, parseCellAddress, readWorkbook } from '../src/sheet.ts';

function workbookBytes(): Uint8Array {
  const book = utils.book_new();
  const first = utils.aoa_to_sheet([
    ['设备', '数量', '合计'],
    ['循环泵', 2, null],
    ['冷却塔', 3, null],
  ]);
  first.C2 = { t: 'n', v: 5, f: 'B2+B3' };
  first['!merges'] = [{ s: { r: 3, c: 0 }, e: { r: 3, c: 2 } }];
  first.A4 = { t: 's', v: '备注：合成数据' };
  utils.book_append_sheet(book, first, '台账');
  utils.book_append_sheet(book, utils.aoa_to_sheet([['隐藏']]), '草稿');
  book.Workbook = { Sheets: [{ Hidden: 0 }, { Hidden: 1 }] };
  return new Uint8Array(write(book, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer);
}

test('a workbook reads as its sheets, cells shown as saved, merges and hidden sheets kept', () => {
  const { sheets } = readWorkbook(workbookBytes());
  assert.deepEqual(sheets.map((s) => [s.name, s.hidden]), [['台账', false], ['草稿', true]]);
  const sheet = sheets[0];
  assert.equal(sheet.cells.get('A2')?.text, '循环泵');
  assert.equal(sheet.cells.get('C2')?.text, '5');
  assert.equal(sheet.cells.get('C2')?.formula, 'B2+B3');
  // the merged row reaches the third column, so the sheet does too
  assert.deepEqual(sheet.range.e, { r: 3, c: 2 });
  assert.deepEqual(mergeAt(sheet, 3, 1)?.s, { r: 3, c: 0 });
  assert.equal(mergeAt(sheet, 1, 1), undefined);
});

test('only a cell inside the sheet is a place to jump to', () => {
  const sheet = readWorkbook(workbookBytes()).sheets[0];
  assert.deepEqual(parseCellAddress(' b3 ', sheet), { r: 2, c: 1 });
  assert.equal(parseCellAddress('D1', sheet), undefined);
  assert.equal(parseCellAddress('A0', sheet), undefined);
  assert.equal(parseCellAddress('第一行', sheet), undefined);
  assert.equal(cellAddress({ r: 2, c: 1 }), 'B3');
  assert.deepEqual([SHEET_ROWS, SHEET_COLS], [100, 20]);
});

test('bytes that are not a workbook are refused instead of read as text', () => {
  assert.throws(() => readWorkbook(new TextEncoder().encode('a,b\n1,2')), /不是 Excel 文件/);
});
