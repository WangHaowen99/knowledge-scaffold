// Card state → markup at a given moment: what shows, in which state, and when.
import type { ComponentType } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { clockFor } from '../cards/timeline';
import type { CardClock } from '../cards/timeline';
import { VIEWS } from '../cards/views';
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

  it('highlights the label whose evidence is open', () => {
    expect(render('answer', state, 5, LIVE, { openEvidenceId: 'ev-p12' })).toContain('kbo-ct kbo-hot kbo-click');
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
});

it('a live card is fresh only within the window', () => {
  expect(clockFor({ t: iso(0) }, T0 + 1000).live).toBe(true);
});
