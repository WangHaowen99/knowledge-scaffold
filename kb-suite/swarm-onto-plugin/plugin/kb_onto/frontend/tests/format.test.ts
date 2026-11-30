import { describe, expect, it } from 'vitest';
import { codeSpans, compactJson, fileKind, highlight, millis, provenanceLabel, seconds, shortTitle } from '../cards/format';
import { asOfLabel, reveal } from '../cards/views';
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

  it('reveals the answer character by character, cites only after a block is complete', () => {
    const blocks = [{ kind: 'b' as const, text: '甲乙丙' }, { kind: 'li' as const, text: '丁戊', cites: [{ kind: 'data' as const, label: '库' }] }];
    expect(reveal(blocks, 2)).toEqual([{ kind: 'b', text: '甲乙', full: false, cites: [] }]);
    expect(reveal(blocks, 4)[1]).toEqual({ kind: 'li', text: '丁', full: false, cites: [{ kind: 'data', label: '库' }] });
    expect(reveal(blocks, 99).every((block) => block.full)).toBe(true);
  });
});

describe('agent switches', () => {
  it('hides agents switched off in the settings; a failed lookup hides nothing', () => {
  expect([...disabledTemplates([{ id: 'kb-modeling', enabled: true }, { id: 'deepanalyze', enabled: false }])]).toEqual(['deepanalyze']);
  expect(disabledTemplates(null).size).toBe(0);
});
});
