// Copyright 2025-2026 leotangcw (唐承文) <tangchengwen@163.com>
// SPDX-License-Identifier: Apache-2.0
// Ported from DeepAnalyze `frontend/src/components/preview/renderers/excelWorkbook.ts` (the Excel original-file
// preview), without its citation matching. Loaded on demand: SheetJS is large.

import { read, utils, type Range } from 'xlsx';

export interface SheetCell {
  row: number;
  col: number;
  address: string;
  text: string;
  raw: string;
  formula?: string;
}

export interface Sheet {
  name: string;
  cells: Map<string, SheetCell>;
  range: Range;
  merges: Range[];
  hidden: boolean;
}

export interface Workbook {
  sheets: Sheet[];
}

/** The grid window drawn at a time. */
export const SHEET_ROWS = 100;
export const SHEET_COLS = 20;

export const cellAddress = utils.encode_cell;
export const columnName = utils.encode_col;
export const rangeAddress = utils.encode_range;

/** Every sheet with its cells as Excel shows them (cached formula results, not recomputed). */
export function readWorkbook(buffer: ArrayBuffer | Uint8Array): Workbook {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  // read() also takes arbitrary text as CSV: a broken download must not look like a one-cell workbook
  if (!((bytes[0] === 0x50 && bytes[1] === 0x4b) || (bytes[0] === 0xd0 && bytes[1] === 0xcf))) {
    throw new Error('不是 Excel 文件的内容');
  }
  const workbook = read(bytes, { type: 'array', cellText: true, cellNF: true, cellFormula: true });
  const sheets = workbook.SheetNames.map((name, index): Sheet => {
    const source = workbook.Sheets[name];
    const cells = new Map<string, SheetCell>();
    const range: Range = { s: { r: 0, c: 0 }, e: { r: 0, c: 0 } };
    for (const [address, cell] of Object.entries(source)) {
      if (!/^[A-Z]+[1-9]\d*$/.test(address) || (cell.v == null && !cell.f)) continue;
      const { r, c } = utils.decode_cell(address);
      cells.set(address, {
        row: r,
        col: c,
        address,
        text: cell.v == null && cell.f ? '（无缓存结果）' : utils.format_cell(cell),
        raw: cell.v == null ? '' : String(cell.v),
        formula: cell.f,
      });
      range.e.r = Math.max(range.e.r, r);
      range.e.c = Math.max(range.e.c, c);
    }
    const merges: Range[] = source['!merges'] || [];
    for (const merge of merges) {
      range.e.r = Math.max(range.e.r, merge.e.r);
      range.e.c = Math.max(range.e.c, merge.e.c);
    }
    return { name, cells, range, merges, hidden: !!workbook.Workbook?.Sheets?.[index]?.Hidden };
  });
  if (!sheets.length) throw new Error('工作簿没有工作表');
  return { sheets };
}

/** A cell address typed by the user ("b12"), inside the sheet; undefined when it is not one. */
export function parseCellAddress(value: string, sheet: Sheet): { r: number; c: number } | undefined {
  const address = value.trim().toUpperCase();
  if (!/^[A-Z]{1,3}[1-9]\d{0,6}$/.test(address)) return undefined;
  const cell = utils.decode_cell(address);
  if (cell.r > sheet.range.e.r || cell.c > sheet.range.e.c) return undefined;
  return cell;
}

/** The merged range a cell belongs to. */
export function mergeAt(sheet: Sheet, r: number, c: number): Range | undefined {
  return sheet.merges.find((m) => r >= m.s.r && r <= m.e.r && c >= m.s.c && c <= m.e.c);
}
