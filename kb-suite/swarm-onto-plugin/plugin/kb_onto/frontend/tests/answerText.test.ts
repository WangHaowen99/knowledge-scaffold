// The answer card's text as onto-hub sends it today: citation markers in the text, tables on one line.
import { describe, expect, it } from 'vitest';
import { prepareAnswer, revealAnswer, splitTables, stripMarkers, takeMarkers } from '../cards/answerText';

describe('citation markers', () => {
  it('come out of the text and name their evidence once', () => {
    expect(takeMarkers('应在 15 分钟内报告调度中心 [ctx:ev_00000000c1a1]。连续三日超过 1% [ctx:ev_00000000c1a1]【ctx：ev_0123456789ab】。'))
      .toEqual({ text: '应在 15 分钟内报告调度中心。连续三日超过 1%。', ids: ['ev_00000000c1a1', 'ev_0123456789ab'] });
    expect(takeMarkers('甲 [ctx:ev_aaaaaaaaaaaa, ev_bbbbbbbbbbbb] 乙').ids).toEqual(['ev_aaaaaaaaaaaa', 'ev_bbbbbbbbbbbb']);
    // a marker that is not an evidence ID still goes, but names nothing
    expect(takeMarkers('丙 [ctx:k1]')).toEqual({ text: '丙', ids: [] });
    expect(takeMarkers('没有标记 [1]')).toEqual({ text: '没有标记 [1]', ids: [] });
  });

  it('a marker cut off at the end of a label goes too', () => {
    expect(stripMarkers('值班员应在 15 分钟内报告调度中心 [ctx:ev_9')).toBe('值班员应在 15 分钟内报告调度中心');
    expect(stripMarkers(undefined)).toBe('');
  });

  it('become source labels of their block unless the block cites that evidence already', () => {
    const [piece] = prepareAnswer([{ kind: 'p', text: '报告调度 [ctx:ev_aaaaaaaaaaaa] [ctx:ev_bbbbbbbbbbbb]',
      cites: [{ kind: 'rule', label: '失水率超限上报', evidence_id: 'ev_bbbbbbbbbbbb' }] }]);
    expect(piece.segments).toEqual([{ kind: 'text', text: '报告调度' }]);
    expect(piece.cites).toEqual([
      { kind: 'rule', label: '失水率超限上报', evidence_id: 'ev_bbbbbbbbbbbb' },
      { kind: 'source', label: '', evidence_id: 'ev_aaaaaaaaaaaa' },
    ]);
  });
});

describe('tables', () => {
  it('a table joined onto one line is cut into rows by its column count', () => {
    expect(splitTables('| 项目 | 数值 ||---|---:|| 补水量合计 | 446.4 m³ || 失水率 | 1.4% |')).toEqual([
      { kind: 'table', head: ['项目', '数值'], rows: [['补水量合计', '446.4 m³'], ['失水率', '1.4%']] },
    ]);
  });

  it('a table on its own lines, with text around it and an empty cell', () => {
    expect(splitTables('计算如下：\n| 判定线 | 阈值 | 依据 |\n| --- | --- | --- |\n| 上报线 | > 1% | |\n| 查漏线 | > 2% | 规则 |\n结论见下。')).toEqual([
      { kind: 'text', text: '计算如下：' },
      { kind: 'table', head: ['判定线', '阈值', '依据'], rows: [['上报线', '> 1%', ''], ['查漏线', '> 2%', '规则']] },
      { kind: 'text', text: '结论见下。' },
    ]);
  });

  it('text with pipes but no delimiter row stays text', () => {
    expect(splitTables('A | B 两种情况')).toEqual([{ kind: 'text', text: 'A | B 两种情况' }]);
    expect(splitTables('| 只有表头 ||---|')).toEqual([{ kind: 'text', text: '| 只有表头 ||---|' }]);
  });

  it('markers inside cells go to the block labels', () => {
    const [piece] = prepareAnswer([{ kind: 'p', text: '| 线 | 依据 ||---|---|| 上报线 | 15 分钟内报告 [ctx:ev_00000000c1a1] |' }]);
    expect(piece.segments).toEqual([{ kind: 'table', head: ['线', '依据'], rows: [['上报线', '15 分钟内报告']] }]);
    expect(piece.cites.map((cite) => cite.evidence_id)).toEqual(['ev_00000000c1a1']);
  });
});

describe('other Markdown left in a block', () => {
  it('a lone rule and a quote', () => {
    const pieces = prepareAnswer([{ kind: 'p', text: '---' }, { kind: 'p', text: '> 补水量来自运行数据库' }, { kind: 'li', text: '> 不是引用' }]);
    expect(pieces.map((piece) => piece.kind)).toEqual(['hr', 'quote', 'li']);
    expect(pieces[1].segments).toEqual([{ kind: 'text', text: '补水量来自运行数据库' }]);
  });
});

describe('typing', () => {
  it('reveals text by the character and labels only after a block is complete', () => {
    const pieces = prepareAnswer([{ kind: 'b', text: '甲乙丙' }, { kind: 'li', text: '丁戊', cites: [{ kind: 'data', label: '库' }] }]);
    const two = revealAnswer(pieces, 2);
    expect(two.map((part) => [part.segments, part.full])).toEqual([[[{ kind: 'text', text: '甲乙' }], false]]);
    const four = revealAnswer(pieces, 4);
    expect(four[1].segments).toEqual([{ kind: 'text', text: '丁' }]);
    expect(four[1].full).toBe(false);
    expect(revealAnswer(pieces, 99).every((part) => part.full)).toBe(true);
  });

  it('reveals a table by the row, the head first', () => {
    const pieces = prepareAnswer([{ kind: 'p', text: '| 甲 | 乙 ||---|---|| 一 | 二 || 三 | 四 |' }]);
    expect(pieces[0].length).toBe(6);
    const table = (count: number) => revealAnswer(pieces, count)[0].segments[0];
    expect(table(2)).toEqual({ kind: 'table', head: ['甲', '乙'], rows: [] });
    expect(table(5)).toEqual({ kind: 'table', head: ['甲', '乙'], rows: [['一', '二']] });
    expect(revealAnswer(pieces, 6)[0].full).toBe(true);
  });

  it('a rule waits for the text before it', () => {
    const pieces = prepareAnswer([{ kind: 'p', text: '甲乙' }, { kind: 'p', text: '---' }, { kind: 'p', text: '丙' }]);
    expect(revealAnswer(pieces, 1).length).toBe(1);
    expect(revealAnswer(pieces, 2).map((part) => part.piece.kind)).toEqual(['p', 'hr']);
  });
});
