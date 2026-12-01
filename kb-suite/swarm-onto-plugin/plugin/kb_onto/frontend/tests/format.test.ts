import { describe, expect, it } from 'vitest';
import { changeRows, codeSpans, compactJson, fileKind, highlight, millis, provenanceLabel, seconds, shortTitle } from '../cards/format';
import { asOfLabel } from '../cards/views';
import { disabledTemplates } from '../agents';

describe('text shaping', () => {
  it('shortens document titles and labels a provenance', () => {
    expect(shortTitle('一次网运行调度规程（2025 修订）.pdf')).toBe('一次网运行调度规程');
    expect(provenanceLabel({ doc: { title: '一次网运行调度规程（2025 修订）.pdf', page: 13 } })).toBe('一次网运行调度规程 · 第 13 页');
    expect(provenanceLabel({ doc: { title: '值班手册.docx', locator: '3.1 节' } })).toBe('值班手册 · 3.1 节');
    expect(provenanceLabel(undefined)).toBe('');
  });

  it('lays JSON out on short lines as the drawer design does', () => {
    expect(compactJson({ station: 'S03', day: '2026-11-29', makeup_m3h: 18.6, circ_m3h: 1330 }))
      .toBe('{"station": "S03", "day": "2026-11-29",\n "makeup_m3h": 18.6, "circ_m3h": 1330}');
    expect(compactJson({})).toBe('{}');
    expect(compactJson([1, 2])).toContain('1');
  });

  it('marks strings and keywords only', () => {
    const tokens = highlight("SELECT a FROM t WHERE s = 'S03'");
    expect(tokens.filter((t) => t.kind === 'k').map((t) => t.text)).toEqual(['SELECT', 'FROM', 'WHERE']);
    expect(tokens.filter((t) => t.kind === 's').map((t) => t.text)).toEqual(["'S03'"]);
    expect(tokens.map((t) => t.text).join('')).toBe("SELECT a FROM t WHERE s = 'S03'");
  });

  it('formats durations, file kinds, code spans and the data cut-off', () => {
    expect(seconds(400)).toBe('0.4 s');
    expect(millis(31.2)).toBe('31 ms');
    expect(fileKind('a.XLSX')).toBe('xls');
    expect(fileKind(undefined)).toBe('md');
    expect(codeSpans('试查 `makeup_flow` · 3 号站')).toEqual([
      { text: '试查 ', code: false }, { text: 'makeup_flow', code: true }, { text: ' · 3 号站', code: false }]);
    expect(asOfLabel('2026-11-30T00:00:00+08:00')).toBe('11-29 24:00');
    expect(asOfLabel('2026-03-01T00:00:00Z')).toBe('02-28 24:00');
    expect(asOfLabel('2026-11-29T16:30:00+08:00')).toBe('11-29 16:30');
    expect(asOfLabel('昨天')).toBe('昨天');
  });
});

describe('agent switches', () => {
  it('hides agents switched off in the settings; a failed lookup hides nothing', () => {
  expect([...disabledTemplates([{ id: 'kb-modeling', enabled: true }, { id: 'deepanalyze', enabled: false }])]).toEqual(['deepanalyze']);
  expect(disabledTemplates(null).size).toBe(0);
});
});

describe('publish card changes', () => {
  it('reads the modeling event shape: counts per type, modified and removed entries', () => {
    const rows = changeRows({
      added: { objects: 6, rules: 30, metrics: 0 },
      modified: [{ type: 'object', key: '补水泵', summary: '修改「补水泵」' }, { type: 'rule', key: '失水率超限上报', summary: '阈值 1.5% → 1%' }],
      removed: [{ type: 'operation', key: '旧操作' }],
    });
    expect(rows).toEqual([
      { op: 'add', type: 'object', title: '6 个对象' },
      { op: 'add', type: 'rule', title: '30 条规则' },
      { op: 'modify', type: 'object', title: '补水泵', note: undefined },
      { op: 'modify', type: 'rule', title: '失水率超限上报', note: '阈值 1.5% → 1%' },
      { op: 'remove', type: 'operation', title: '旧操作', note: undefined },
    ]);
  });

  it('reads the list shape of a version diff', () => {
    expect(changeRows([{ op: 'add', type: 'metric', key: 'm', title: '失水率' }, { op: 'remove', type: 'rule', key: 'r' }])).toEqual([
      { op: 'add', type: 'metric', title: '失水率', note: undefined },
      { op: 'remove', type: 'rule', title: 'r', note: undefined },
    ]);
    expect(changeRows(undefined)).toEqual([]);
    expect(changeRows({ added: {}, modified: [], removed: [] })).toEqual([]);
  });
});
