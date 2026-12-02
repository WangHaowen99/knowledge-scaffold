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

  it('shows a knowledge base with its folder, and a locked package without a remove button', () => {
    const html = chips({
      kbs: [{ kb_id: 'kb_a', name: '换热站运维知识库', folder: { path: '设备手册', name: '设备手册' } }],
      package: { id: 'pkg_1', name: '换热站运维本体', version: '1.3.0', mode: 'locked' },
      locked: true,
    });
    expect(html).toContain('kbo-cchip kbo-cchip-kb');
    expect(html).toContain('kbo-cchip kbo-cchip-pkg');
    expect(html).toMatch(/换热站运维知识库<svg class="kbo-i kbo-sep"[^>]*>.*?<\/svg>设备手册/);
    expect(html).toContain('<span class="kbo-v">v1.3.0</span>');
    expect(html).toContain('kbo-lk');
    expect(html.match(/kbo-x/g)?.length).toBe(1); // only the knowledge base can be removed
    expect(html).not.toContain('kbo-kt'); // no letter tiles
  });

  it('renders nothing without picks', () => {
    expect(chips({})).toBe('');
  });
});
