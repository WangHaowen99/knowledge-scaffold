// The evidence drawer's markup for a calculation: the head and the run environment follow how the script ran.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { EvidenceDrawerView } from '../drawer/EvidenceDrawer';
import type { CalcEvidence } from '../cards/types';

const calc = (sandbox: CalcEvidence['sandbox']): CalcEvidence => ({
  kind: 'calc', script: { path: 'scripts/calc_loss_rate.py', package_version: '1.3.0' }, elapsed_ms: 100, exit_code: 0,
  input: { a: 1 }, output: { b: 2 }, sandbox, source: 'print(1)',
});

const html = (ev: CalcEvidence) => renderToStaticMarkup(<EvidenceDrawerView evidence={ev} error={null} at={0} now={10_000} />);

describe('calculation drawer', () => {
  it('a script run locally says so, with the reason under the run environment', () => {
    const out = html(calc({ mode: 'local', network: 'on', files: 'workspace', timeout_s: 300, reason: '数据源是数据网关时不进沙箱' }));
    expect(out).toContain('calc_loss_rate.py · 本地运行');
    expect(out).not.toContain('沙箱运行');
    expect(out).toContain('<b>工作区</b>');
    expect(out).toContain('数据源是数据网关时不进沙箱');
  });

  it('an output the script printed as JSON text reads as keys and values', () => {
    const out = html({ ...calc({ mode: 'local' }), output: '{"loss_rate":1.26}' });
    expect(out).not.toContain('\\&quot;');
    expect(out.replace(/<[^>]+>/g, '')).toContain('{&quot;loss_rate&quot;: 1.26}');
  });

  it('a script run in the sandbox shows no reason', () => {
    const out = html(calc({ mode: 'jiuwenbox', network: 'off', files: 'read_only_package', timeout_s: 10, reason: '不该出现' }));
    expect(out).toContain('calc_loss_rate.py · 沙箱运行');
    expect(out).toContain('<b>只读本体包</b>');
    expect(out).not.toContain('不该出现');
  });
});
