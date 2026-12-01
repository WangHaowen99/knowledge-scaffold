import { describe, expect, it } from 'vitest';
import { calcTitle, headerParts } from '../drawer/EvidenceDrawer';
import { runLabel } from '../cards/format';

describe('the source page running head', () => {
  it('shows the document then its chapter, as onto-hub sends them', () => {
    expect(headerParts({ title: '一次网运行调度规程（2025 修订）', section: '第四章　失水与补水' }))
      .toEqual(['一次网运行调度规程（2025 修订）', '第四章　失水与补水']);
    expect(headerParts({ title: '失水补水管理规定', section: '' })).toEqual(['失水补水管理规定']);
    expect(headerParts(undefined)).toEqual([]);
  });
});

describe('the calculation head', () => {
  it('says how the script actually ran, as the step and evidence cards do', () => {
    expect(runLabel('jiuwenbox')).toBe('沙箱运行');
    expect(runLabel('local')).toBe('本地运行');
    expect(runLabel(undefined)).toBe('运行');
    const script = { path: 'scripts/calc_loss_rate.py' };
    expect(calcTitle({ kind: 'calc', script, sandbox: { mode: 'local', network: 'on', reason: '数据源不进沙箱' } }))
      .toBe('calc_loss_rate.py · 本地运行');
    expect(calcTitle({ kind: 'calc', script, sandbox: { mode: 'jiuwenbox', network: 'off' } })).toBe('calc_loss_rate.py · 沙箱运行');
    // a sandbox block without a mode is not taken as a sandbox
    expect(calcTitle({ kind: 'calc', script, sandbox: { network: 'on', timeout_s: 300 } })).toBe('calc_loss_rate.py · 运行');
    // onto-hub's own words win
    expect(calcTitle({ kind: 'calc', script, title: '失水率计算.md · 本地运行', sandbox: { mode: 'local' } })).toBe('失水率计算.md · 本地运行');
  });
});
