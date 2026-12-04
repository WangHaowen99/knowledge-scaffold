// Under the composer: which pickers each agent gets, which host controls are hidden, and how picks show as chips.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { AGENTS, picksPackage } from '../agents';
import { Chips, hideFor } from '../composer/Toolbar';
import type { ContextHandle, SessionContext } from '../composer/context';

function chips(ctx: Partial<SessionContext>): string {
  const handle: ContextHandle = {
    ctx: { agent: null, kbs: [], package: null, connectors: [], ...ctx },
    error: null,
    update: async () => null,
  };
  return renderToStaticMarkup(<Chips handle={handle} />);
}

describe('composer pickers', () => {
  it('gives the package picker to the modeling and consumer agents only', () => {
    expect(picksPackage(AGENTS.model)).toBe(true);
    expect(picksPackage(AGENTS.consume)).toBe(true);
    expect(picksPackage(AGENTS.jiuwen)).toBe(false);
    expect(picksPackage(AGENTS.da)).toBe(false);
  });

  it('hides the project folder for DeepAnalyze and keeps everything for Jiuwen', () => {
    expect(hideFor({ agentTemplateName: 'kb-consumer' })).toEqual({ mode: true, permission: true, projectDir: true });
    expect(hideFor({ agentTemplateName: 'deepanalyze' })).toEqual({ projectDir: true });
    expect(hideFor({})).toEqual({});
  });

  it('shows legacy folder picks as one knowledge base and keeps the package lock', () => {
    const html = chips({
      kbs: [{ kb_id: 'synthetic_kb_a', name: '示例知识库 A' },
        { kb_id: 'synthetic_kb_a', name: '示例知识库 A', folder: { path: 'example', name: '示例目录' } }],
      package: { id: 'synthetic_pkg', name: '示例本体包', version: '1.3.0', mode: 'locked' },
      locked: true,
    });
    expect(html).toContain('kbo-cchip kbo-cchip-kb');
    expect(html).toContain('kbo-cchip kbo-cchip-pkg');
    expect(html.match(/示例知识库 A/g)).toHaveLength(1);
    expect(html).not.toContain('示例目录');
    expect(html).toContain('<span class="kbo-v">v1.3.0</span>');
    expect(html).toContain('kbo-lk');
    expect(html.match(/kbo-x/g)?.length).toBe(1); // only the knowledge base can be removed
    expect(html).not.toContain('kbo-kt'); // no letter tiles
  });

  it('renders nothing without picks', () => {
    expect(chips({})).toBe('');
  });
});
