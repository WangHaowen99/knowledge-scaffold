// Synthetic tables only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CSV_PREVIEW_MAX_ROWS, decodeCsvBytes, delimiterLabel, parseCsvTable } from '../src/csvTable.ts';

test('the header line decides the separator; one inside quotes does not count', () => {
  const semicolons = parseCsvTable('名称;说明\n"甲,乙";"含,逗号"\n');
  assert.equal(semicolons.delimiter, ';');
  assert.deepEqual(semicolons.headers, ['名称', '说明']);
  assert.deepEqual(semicolons.rows, [['甲,乙', '含,逗号']]);
  assert.equal(parseCsvTable('a\tb\n1\t2').delimiter, '\t');
  assert.equal(delimiterLabel('\t'), '制表符');
});

test('quotes, line endings and blank lines are read as the file holds them', () => {
  const table = parseCsvTable('\n\nid,备注\r\n1,"第一行\n第二行"\r2,"说 ""好"""\n\n3,5"6\n\n');
  assert.deepEqual(table.headers, ['id', '备注']);
  assert.deepEqual(table.rows, [
    ['1', '第一行\n第二行'],
    ['2', '说 "好"'],
    ['', ''],
    ['3', '5"6'],
  ]);
});

test('short rows are padded, and rows past the cap are counted, not kept', () => {
  assert.deepEqual(parseCsvTable('a,b,c\n1\n').rows, [['1', '', '']]);
  const many = ['n', ...Array.from({ length: 12 }, (_, i) => String(i))].join('\n');
  const capped = parseCsvTable(many, 10);
  assert.equal(capped.rows.length, 10);
  assert.equal(capped.truncatedRows, 2);
  assert.equal(CSV_PREVIEW_MAX_ROWS, 50_000);
  assert.deepEqual(parseCsvTable(' \n\n'), { headers: [], rows: [], delimiter: ',', truncatedRows: 0 });
});

test('bytes are decoded as UTF-16 by their BOM, UTF-8, or the legacy Chinese encoding that reads as Chinese', () => {
  const utf16 = new Uint8Array([0xff, 0xfe, 0x61, 0x00, 0x2c, 0x00, 0x62, 0x00]);
  assert.equal(decodeCsvBytes(utf16), 'a,b');
  assert.equal(decodeCsvBytes(new TextEncoder().encode('城市,数量')), '城市,数量');
  // 「姓名,城市\n张三,北京」 in GBK
  const gbk = new Uint8Array([0xd0, 0xd5, 0xc3, 0xfb, 0x2c, 0xb3, 0xc7, 0xca, 0xd0, 0x0a, 0xd5, 0xc5, 0xc8, 0xfd, 0x2c, 0xb1, 0xb1, 0xbe, 0xa9]);
  assert.equal(decodeCsvBytes(gbk), '姓名,城市\n张三,北京');
});
