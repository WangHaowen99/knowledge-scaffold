// Copyright 2025-2026 leotangcw (唐承文) <tangchengwen@163.com>
// SPDX-License-Identifier: Apache-2.0
// Ported from DeepAnalyze `frontend/src/components/preview/renderers/csvTable.ts` (the CSV original-file preview).

/**
 * CSV decoding and parsing for the original-file preview: pure, so node tests load it directly.
 *
 * A preview shows the file's own text, so the bytes are walked here instead of handed to a spreadsheet library
 * (which would infer cell types).
 */

export const CSV_PREVIEW_MAX_ROWS = 50_000;
export const CSV_PREVIEW_PAGE_ROWS = 100;

export interface CsvTable {
  /** The first non-blank record. Empty when the file has no content at all. */
  headers: string[];
  /** Records after the header, padded to `headers.length`. Blank lines inside the file are kept. */
  rows: string[][];
  /** The sniffed field separator, so the status line can say which one was assumed. */
  delimiter: string;
  /** Records dropped because of the row cap. 0 means nothing was dropped. */
  truncatedRows: number;
}

const DELIMITERS = [',', '\t', ';', '|'] as const;

const COMMON_HAN = new Set(
  // frequent simplified characters
  '的一是不了在人有我他这个上们来到时大地为子中你说生国年着就那和要她出也得里后自以会家可下而过天去能对小多然于心学么之都好看起发当没成只如事把还用第样道想作种开美总从无情己面最女但现前些所同日手又行意动方期它头经长儿回位分爱老因很给名法间斯知世什两次使身者被高已亲其进此话常与活正感' +
    // frequent traditional characters that differ from the simplified ones
    '們這國時會來對學經動開業東語錄壓器機車電腦網際檔案資訊系統測試確認狀態處理結果記錄設備運行人員溫度壓員價單導時週專案預算討論對象檢視與環境題標準備註記錄辦法處臺灣區縣市鎮村號樓層電話傳真電子郵件位址帳號密碼權限設定變更申請審核通過駁回' +
    // surnames, numerals and common table fields, so repeated sample rows still score as text
    '二三四五六七八九十百千万億零张張李王赵趙陈陳林刘劉黄黃吴吳孙孫周徐朱胡郭何罗羅高郑鄭谢謝宋唐许許邓鄧曹曾彭萧蕭田董袁潘' +
    '简簡繁體文字符件客戶户銷销售總额額收支財财稅税账帳資资產产利润潤费費货貨号號部門门城北南西省村地址区區县縣公司项目項目数數量库存庫订訂单單余餘款表合计計' +
    // frequent nouns shared by both scripts
    '温度记录人员确认系统资讯测试档案车机机器压录东开业动经对来会时国这些们数据请需将并为可于下不中大风电水火金木土日月星',
);

/** How much of a decoding's Han text is common characters; -1 without any Han character (no vote). */
function commonHanRatio(text: string): number {
  let cjk = 0;
  let common = 0;
  for (const ch of text) {
    if (ch >= '一' && ch <= '鿿') {
      cjk += 1;
      if (COMMON_HAN.has(ch)) common += 1;
    }
  }
  return cjk === 0 ? -1 : common / cjk;
}

/** Decode original CSV bytes; UTF-16 by BOM, UTF-8, then the better scoring of GBK and Big5. */
export function decodeCsvBytes(bytes: ArrayBuffer | Uint8Array): string {
  const raw = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  if (raw.length >= 2 && ((raw[0] === 0xff && raw[1] === 0xfe) || (raw[0] === 0xfe && raw[1] === 0xff))) {
    return new TextDecoder(raw[0] === 0xff ? 'utf-16le' : 'utf-16be').decode(raw);
  }
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(raw);
  } catch {
    // both legacy candidates are tried: decoding without an error does not tell them apart
  }
  const candidates: Array<{ text: string; score: number }> = [];
  for (const label of ['gbk', 'big5']) {
    try {
      const text = new TextDecoder(label, { fatal: true }).decode(raw);
      const score = commonHanRatio(text);
      if (score >= 0.2) candidates.push({ text, score });
    } catch {
      // a codec the runtime lacks, or bytes it rejects: not a candidate
    }
  }
  // Big5 wins a tie, as in DA's text and CSV ingestion
  if (candidates.length) return candidates.reduce((best, c) => (c.score >= best.score ? c : best)).text;
  return new TextDecoder('utf-8').decode(raw);
}

/** The first line that is not entirely blank, used only for delimiter sniffing. */
function firstNonEmptyLine(source: string): string {
  let start = 0;
  for (let i = 0; i < source.length; i += 1) {
    const ch = source[i];
    if (ch !== '\n' && ch !== '\r') continue;
    const line = source.slice(start, i);
    if (line.trim()) return line;
    if (ch === '\r' && source[i + 1] === '\n') i += 1;
    start = i + 1;
  }
  const line = source.slice(start);
  return line.trim() ? line : '';
}

/** The separator that splits the header line into the most fields (comma wins ties); quoted ones do not count. */
function detectDelimiter(source: string): string {
  const line = firstNonEmptyLine(source);
  if (!line) return ',';
  let best = ',';
  let bestCount = 0;
  for (const candidate of DELIMITERS) {
    const count = parseRecords(line, candidate, 0).records[0]?.length ?? 0;
    if (count > bestCount) {
      best = candidate;
      bestCount = count;
    }
  }
  return best;
}

/**
 * RFC 4180 records. A quote opens a quoted field only at the start of a field, so `a,5"6,b` stays literal.
 * Line endings may be `\r\n`, `\n` or a lone `\r`.
 */
function parseRecords(source: string, delimiter: string, maxRecords: number): { records: string[][]; truncatedRows: number } {
  const records: string[][] = [];
  let truncatedRows = 0;
  let row: string[] = [];
  let field = '';
  let quoted = false;
  let atFieldStart = true;

  const endField = () => {
    row.push(field);
    field = '';
    atFieldStart = true;
  };
  const endRecord = () => {
    endField();
    // index 0 is the header, so `maxRecords` is the number of data rows kept
    if (records.length <= maxRecords) records.push(row);
    else truncatedRows += 1;
    row = [];
  };

  for (let i = 0; i < source.length; i += 1) {
    const ch = source[i];
    if (quoted) {
      if (ch === '"') {
        if (source[i + 1] === '"') {
          field += '"';
          i += 1;
        } else quoted = false;
      } else field += ch;
      continue;
    }
    if (ch === '"' && atFieldStart) {
      quoted = true;
      atFieldStart = false;
      continue;
    }
    if (ch === delimiter) {
      endField();
      continue;
    }
    if (ch === '\r') {
      endRecord();
      if (source[i + 1] === '\n') i += 1;
      continue;
    }
    if (ch === '\n') {
      endRecord();
      continue;
    }
    field += ch;
    atFieldStart = false;
  }
  // an unterminated quoted field keeps what was read
  if (field !== '' || row.length) endRecord();
  return { records, truncatedRows };
}

const isBlankRecord = (record: string[]) => record.every((cell) => !cell.trim());

/**
 * A header and data rows. Leading and trailing blank records are dropped, blank records between rows kept; rows
 * shorter than the header are padded, longer ones keep their extra cells (the grid shows the header's columns).
 */
export function parseCsvTable(text: string, maxRows = CSV_PREVIEW_MAX_ROWS): CsvTable {
  const source = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  const delimiter = detectDelimiter(source);
  const { records, truncatedRows } = parseRecords(source, delimiter, maxRows);

  let start = 0;
  let end = records.length;
  while (start < end && isBlankRecord(records[start])) start += 1;
  while (end > start && isBlankRecord(records[end - 1])) end -= 1;

  const kept = records.slice(start, end);
  if (!kept.length) return { headers: [], rows: [], delimiter, truncatedRows: 0 };
  const headers = kept[0];
  const rows = kept
    .slice(1)
    .map((record) => (record.length < headers.length ? [...record, ...new Array<string>(headers.length - record.length).fill('')] : record));
  return { headers, rows, delimiter, truncatedRows };
}

/** How the status line names a separator. */
export function delimiterLabel(delimiter: string): string {
  return delimiter === '\t' ? '制表符' : delimiter;
}
