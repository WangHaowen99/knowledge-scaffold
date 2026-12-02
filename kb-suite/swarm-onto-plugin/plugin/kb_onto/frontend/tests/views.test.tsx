// Card state → markup at a given moment: what shows, in which state, and when.
import type { ComponentType } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { clockFor } from '../cards/timeline';
import type { CardClock } from '../cards/timeline';
import { VIEWS, waitingWords } from '../cards/views';
import type { ViewProps } from '../cards/views';
import type { Card } from '../cards/types';

const T0 = Date.parse('2026-11-30T01:00:00Z');
const iso = (seconds: number) => new Date(T0 + seconds * 1000).toISOString();
const LIVE: CardClock = { live: true, offset: 0, seenAt: T0 };
const HISTORY: CardClock = { live: false, offset: 0, seenAt: T0 };

function render(type: string, state: Record<string, unknown>, at: number, clock: CardClock = LIVE,
  extra: Partial<ViewProps<never>> = {}): string {
  const card: Card = { card_id: 'crd_1', run_id: 'run_1', type, rev: 1, state, actions: [{ id: 'publish', enabled: true }] };
  const View = VIEWS[type];
  const props = {
    card, clock, now: T0 + at * 1000, act: async () => undefined, enabled: (id: string) => id === 'publish',
    openEvidence: () => undefined, openPackage: () => undefined, openEvidenceId: null, ...extra,
  } as unknown as ViewProps<never>;
  const Component = View as unknown as ComponentType<ViewProps<never>>;
  return renderToStaticMarkup(<Component {...props} />);
}

const count = (html: string, needle: string) => html.split(needle).length - 1;

describe('steps', () => {
  const state = {
    t: iso(0),
    items: [
      { label: '查运行数据', target: 'makeup_flow', result: '24 行', state: 'done', t0: iso(0), t1: iso(0.2) },
      { label: '运行脚本', target: 'calc_loss_rate.py', result: '沙箱 0.4 s', state: 'done', t0: iso(0), t1: iso(0.3) },
      { label: '匹配规则', target: '失水率超限上报', state: 'running', t0: iso(0) },
    ],
  };

  it('shows each step 1.1 s after the one before, spinning at least a second', () => {
    const early = render('steps', state, 0.5);
    expect(count(early, 'class="kbo-st"')).toBe(1);
    expect(early).toContain('进行中');
    const later = render('steps', state, 2.3);
    expect(count(later, 'class="kbo-st"')).toBe(3);
    expect(later).toContain('24 行');
    expect(later).toContain('沙箱 0.4 s');
    expect(later).toContain('进行中');
    expect(render('steps', state, 2.0)).not.toContain('沙箱 0.4 s');
  });

  it('shows a step from history at its end state at once', () => {
    const html = render('steps', state, 0, HISTORY);
    expect(count(html, 'class="kbo-st"')).toBe(3);
    expect(html).toContain('沙箱 0.4 s');
  });
});

describe('reasoning path', () => {
  const state = {
    t: iso(0),
    nodes: ['换热站', '一次网', '补水泵'].map((label, i) => ({ id: `n${i}`, no: i + 1, label, type: 'object', value: `v${i}`, t: iso(0) })),
    edges: [{ from: 'n0', to: 'n1', label: '供热' }, { from: 'n1', to: 'n2', label: '补水' }],
    context_nodes: [{ id: 'd', label: '补水箱', type: 'object' }],
  };

  it('brings the nodes in one by one, labels an edge once it is drawn, dims the context last', () => {
    expect(render('reasoning_path', state, 0.5)).toContain('1 个节点');
    const mid = render('reasoning_path', state, 1.0);
    expect(mid).toContain('2 个节点');
    expect(count(mid, 'class="kbo-pl"')).toBe(1);
    expect(mid).not.toContain('补水</div>');
    const done = render('reasoning_path', state, 3);
    expect(done).toContain('3 个节点');
    expect(count(done, 'class="kbo-pl"')).toBe(2);
    expect(done).toContain('kbo-dim');
    expect(render('reasoning_path', state, 1.5)).not.toContain('kbo-dim');
  });
});

describe('answer', () => {
  const state = {
    t: iso(0), streaming: false,
    blocks: [
      { kind: 'b', text: '失水率 1.40%。' },
      { kind: 'p', text: '应在 15 分钟内报告', cites: [{ kind: 'source', label: '规程 · 第 12 页', evidence_id: 'ev-p12' }] },
    ],
  };

  it('types at 32 characters a second with a cursor; labels follow a finished block', () => {
    const typing = render('answer', state, 0.25);
    expect(typing).toContain('<b>失水率 1.40</b>');
    expect(typing).toContain('kbo-ans-cursor');
    expect(typing).not.toContain('规程 · 第 12 页');
    const done = render('answer', state, 5);
    expect(done).toContain('规程 · 第 12 页');
    expect(done).not.toContain('kbo-ans-cursor');
    expect(done).toContain('data-evidence="ev-p12"');
  });

  it('marks a source label with its file type', () => {
    const blocks = [{ kind: 'p', text: '按规定上报', cites: [
      { kind: 'source', label: '失水补水管理规定 · 第 3 条', evidence_id: 'ev-d', file: 'doc' },
      { kind: 'source', label: '补水泵铭牌参数', evidence_id: 'ev-x', file: 'xls' },
      { kind: 'source', label: '调度规程 · 第 12 页', evidence_id: 'ev-p' }] }];
    const html = render('answer', { t: iso(0), streaming: false, blocks }, 30);
    expect(html).toContain('kbo-fi-doc">DOC</span>失水补水管理规定');
    expect(html).toContain('kbo-fi-xls">XLS</span>补水泵铭牌参数');
    expect(html).toContain('kbo-fi-pdf">PDF</span>调度规程');
    const question = render('question', { t: iso(0), title: '?', options: [], answered: false,
      cite: { doc: { title: '失水补水管理规定.docx' } } }, 1);
    expect(question).toContain('kbo-fi-doc');
  });

  it('highlights the label whose evidence is open', () => {
    expect(render('answer', state, 5, LIVE, { openEvidenceId: 'ev-p12' })).toContain('kbo-ct kbo-hot kbo-click');
  });

  it('turns the consumer markers into labels and a table joined onto one line into a table', () => {
    const blocks = [
      { kind: 'p', text: '| 判定线 | 阈值 | 依据 ||---|---|---|| 上报线 | > 1% | 15 分钟内报告调度中心 [ctx:ev_00000000c1a1] |' },
      { kind: 'p', text: '连续三日超过 1% 列为重点排查 [ctx:ev_00000000c1a1]。',
        cites: [{ kind: 'rule', label: '失水率重点排查', evidence_id: 'ev_000000000001' }] },
      { kind: 'p', text: '按规程上报 [ctx:ev_000000000002]', cites: [{ kind: 'source', label: '调度规程 · 第 12 页', evidence_id: 'ev_000000000002' }] },
    ];
    const html = render('answer', { t: iso(0), streaming: false, blocks }, 30);
    expect(html).not.toContain('[ctx:');
    expect(html).not.toContain('||');
    expect(html).toContain('<table class="kbo-atable"><thead><tr><th>判定线</th><th>阈值</th><th>依据</th></tr></thead>');
    expect(html).toContain('<td>15 分钟内报告调度中心</td>');
    // the marker's evidence is a label of its block; without a name lookup it reads 原文
    expect(count(html, 'data-evidence="ev_00000000c1a1"')).toBe(2);
    expect(html).toContain('原文</span>');
    // evidence the block cites already is not labelled twice
    expect(count(html, 'data-evidence="ev_000000000002"')).toBe(1);
  });

  it('names a marker label after another label of the card for the same evidence', () => {
    const blocks = [
      { kind: 'p', text: '上报 [ctx:ev_00000000c1a1]' },
      { kind: 'p', text: '查漏', cites: [{ kind: 'source', label: '失水补水管理规定 · 第 4 页', evidence_id: 'ev_00000000c1a1' }] },
    ];
    const html = render('answer', { t: iso(0), streaming: false, blocks }, 30, HISTORY);
    expect(count(html, '失水补水管理规定 · 第 4 页')).toBe(2);
    expect(html).not.toContain('原文</span>');
  });

  it('keeps a cursor at the end while the answer is still being written', () => {
    expect(render('answer', { ...state, streaming: true }, 5)).toContain('kbo-ans-cursor');
  });
});

describe('modeling cards', () => {
  it('fills the material bars over 2.4 s', () => {
    const state = { t: iso(0), summary: '读取运行规程 46 份', done: false, groups: [{ name: '一次网', used: 12, total: 18 }] };
    expect(render('material_analysis', state, 0.1)).toContain('<b>0</b> / 18');
    expect(render('material_analysis', state, 3)).toContain('<b>12</b> / 18');
    expect(render('material_analysis', state, 3)).toContain('进行中');
  });

  it('preselects the recommended option and shows the answer once confirmed', () => {
    const state = { t: iso(0), title: '是同一个吗？', options: [{ id: 'a', label: '不同' }, { id: 'b', label: '同一个', recommended: true }],
      cite: { doc: { title: '一次网运行调度规程（2025 修订）.pdf', page: 13 } }, answered: false };
    const open = render('question', state, 1);
    expect(open).toContain('<div class="kbo-opt kbo-on"><span class="kbo-rdo"></span>同一个');
    expect(open).toContain('一次网运行调度规程 · 第 13 页');
    expect(open).toContain('kbo-dis'); // the answer action is not enabled on this card
    expect(render('question', { ...state, answered: true }, 1)).toContain('已确认');
  });

  it('says how long an open question has waited, live only', () => {
    expect(waitingWords(iso(0), T0 + 20_000, true)).toBe('等你确认');
    expect(waitingWords(iso(0), T0 + 38 * 60_000 + 5_000, true)).toBe('等你确认 · 已等 38 分钟');
    expect(waitingWords(iso(0), T0 + 38 * 60_000, false)).toBe('');
  });

  it('folds an answered question into one line with the choice, and opens it again on click', () => {
    const state = { t: iso(0), title: '是同一个吗？', options: [{ id: 'a', label: '不同' }, { id: 'b', label: '同一个', recommended: true }],
      selected: 'a', answered: true };
    const html = render('question', state, 1, HISTORY);
    expect(html).toContain('kbo-qsum');
    expect(html).toContain('<span class="kbo-qsum-t">是同一个吗？</span><span class="kbo-qsum-a">不同</span>');
    expect(html).not.toContain('kbo-opt');
    const dropped = render('question', { ...state, selected: undefined, answered: false, withdrawn: true }, 1, HISTORY);
    expect(dropped).toContain('已失效');
    expect(dropped).not.toContain('kbo-qsum-a');
  });

  it('shows a question nobody answered as no longer open, with nothing chosen', () => {
    const state = { t: iso(0), title: '是同一个吗？', options: [{ id: 'a', label: '不同' }, { id: 'b', label: '同一个', recommended: true }],
      selected: 'b', answered: false, withdrawn: true };
    const html = render('question', state, 1);
    expect(html).toContain('已失效');
    expect(html).not.toContain('已确认');
    expect(html).not.toContain('kbo-on');
    expect(html).not.toContain('kbo-btn');
  });

  it('shows counts with changes, and the published state', () => {
    const state = { t: iso(0), version: '1.3.0', counts: { objects: 18, operations: 11 }, delta: { operations: 3 }, published: false };
    const html = render('publish', state, 1);
    expect(html).toContain('v1.3.0 可以发布');
    expect(html).toContain('<b>11</b><em>+3</em>');
    expect(html).toContain('发布 v1.3.0');
    expect(render('publish', { ...state, published: true }, 1)).toContain('已发布');
    const line = render('published_line', { t: iso(0), package_id: 'p', version: '1.3.0', default_for_new: true }, 1);
    expect(line).toContain('已发布 v1.3.0，新会话默认使用');
  });

  it('opens the changes inside the card before publishing; after publishing it goes to the package page', () => {
    const changes = { added: { operations: 3 }, modified: [{ type: 'rule', key: '失水率超限上报', summary: '阈值 1.5% → 1%' }], removed: [] };
    const state = { t: iso(0), version: '1.4.0', package_id: 'p', counts: { operations: 11 }, delta: { operations: 3 }, published: false, changes };
    const closed = render('publish', state, 1);
    expect(closed).toContain('查看变更');
    expect(closed).not.toContain('kbo-changes');
    const open = render('publish', { ...state, changes_open: true }, 1);
    expect(open).toContain('收起变更');
    expect(open).toContain('<span class="kbo-tag kbo-add">新增</span><i class="kbo-d kbo-c-operation"></i><span class="kbo-nm">3 个操作</span>');
    expect(open).toContain('失水率超限上报</span><span class="kbo-ds">阈值 1.5% → 1%</span>');
    const published = render('publish', { ...state, changes_open: true, published: true }, 1);
    expect(published).toContain('已发布');
    expect(published).toContain('查看变更');
    expect(published).not.toContain('kbo-changes');
    expect(render('publish', { ...state, changes: {}, changes_open: true }, 1)).toContain('条目没有变化');
    // onto-hub's list shape, cut short
    const listed = render('publish', { ...state, changes_open: true, changes_total: 3,
      changes: [{ op: 'add', type: 'object', key: 'k', title: '操作票', summary: '' }] }, 1);
    expect(listed).toContain('<span class="kbo-nm">操作票</span>');
    expect(listed).toContain('另有 2 条');
  });

  it('marks a failed check', () => {
    const html = render('check', { t: iso(0), passed: false, items: [{ id: 'x', label: '结构', status: 'fail', value: '3 处' }] }, 1);
    expect(html).toContain('未通过');
    expect(html).toContain('kbo-bad');
  });
});

describe('consumer cards', () => {
  it('spins on opening the package for a second', () => {
    const state = { t: iso(0), package: '换热站运维本体', version: '1.3.0', objects: 18, done: true };
    expect(render('open_package', state, 0.5)).toContain('读取中');
    expect(render('open_package', state, 1.2)).toContain('根目录 · 18 个对象');
  });

  it('lists the AI steps 0.7 s apart and enables the buttons when ready', () => {
    const state = { t: iso(0), objects: ['补水泵', '一次网'], mode: 'ai', ready: true, confirmed: false,
      log: [{ status: 'ok', text: '读表结构', result: '12 张表', t: iso(1) }, { status: 'warn', text: '试查 `x`', t: iso(1) }] };
    const early = render('datasource_setup', state, 1.2);
    expect(count(early, 'class="kbo-l"')).toBe(1);
    expect(early).toContain('kbo-btn kbo-sm kbo-pri kbo-dis');
    const ready = render('datasource_setup', state, 2.1);
    expect(count(ready, 'class="kbo-l"')).toBe(2);
    expect(ready).toContain('<code>x</code>');
    expect(ready).not.toContain('kbo-dis');
    expect(ready).toContain('本题用到 补水泵 · 一次网');
  });

  it('collapses to one line once confirmed', () => {
    const html = render('datasource_setup', { t: iso(0), confirmed: true, summary: '运行数据库 · AI 配置 3 个对象' }, 1, HISTORY);
    expect(html).toContain('接入数据源');
    expect(html).toContain('运行数据库 · AI 配置 3 个对象');
  });

  it('draws the evidence chain row by row and opens what has evidence', () => {
    const state = {
      t: iso(0), package_version: '1.3.0', data_as_of: '2026-11-30T00:00:00+08:00',
      rows: [{ conclusion: { title: '失水率 1.40%', sub: '3 号站' },
        middle: [{ evidence_id: 'ev-calc', kind: 'calc', title: 'calc_loss_rate.py', sub: '0.4 s' }],
        leaves: [{ evidence_id: 'ev-q', kind: 'query', title: '补水量', sub: '24 行' }, { kind: 'source', title: '规程', sub: '第 3 条' }] }],
    };
    const html = render('evidence_chain', state, 2, LIVE, { openEvidenceId: 'ev-q' });
    expect(html).toContain('本体包 v1.3.0 · 数据截至 11-29 24:00');
    expect(html).toContain('kbo-evn kbo-q kbo-hot kbo-click');
    expect(html).toContain('<span class="kbo-etg">计算</span>');
    expect(count(html, 'kbo-click')).toBe(2);
  });

  it('names in the chain head only what the answer had: a package, a data time', () => {
    const rows = [{ conclusion: { title: '要上报' }, leaves: [{ kind: 'source', title: '规程' }] }];
    const kbOnly = render('evidence_chain', { t: iso(0), package_version: null, data_as_of: null, rows }, 5);
    expect(kbOnly).not.toContain('本体包');
    expect(kbOnly).not.toContain('数据截至');
    expect(render('evidence_chain', { t: iso(0), package_version: '1.3.0', rows }, 5)).toContain('<em>本体包 v1.3.0</em>');
  });

  it('leaves the consumer markers out of the chain labels', () => {
    const state = { t: iso(0), package_version: '1.3.0', rows: [{ conclusion: { title: '要上报', sub: '15 分钟内报告调度中心 [ctx:ev_9' } }] };
    const html = render('evidence_chain', state, 5);
    expect(html).toContain('<i>15 分钟内报告调度中心</i>');
  });
});

it('a live card is fresh only within the window', () => {
  expect(clockFor({ t: iso(0) }, T0 + 1000).live).toBe(true);
});
