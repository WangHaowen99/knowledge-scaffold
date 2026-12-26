import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AGENTS, agentOf } from '../agents';
import { useAgentCatalogStore } from '../dev/fakeHost/stores/agentCatalogStore';
import { composerAvailable, DeploymentToolbar } from '../composer/deployment';

vi.mock('../composer/Toolbar', () => ({
  TaskInputToolbar: () => <span>picker</span>,
  TaskInputChips: () => <span>chips</span>,
}));

const catalog = [
  { id: 'native', runtimePackageName: 'native-package' },
  { id: 'external', runtime: { provider_name: 'other' } },
];

afterEach(() => useAgentCatalogStore.setState({ catalog: null }));

describe('knowledge context for native experts', () => {
  it('recognizes only known native templates and keeps built-in engines', () => {
    expect(agentOf('native', null)).toBeNull();
    expect(agentOf('unknown', catalog)).toBeNull();
    expect(agentOf('external', catalog)).toBeNull();
    expect(agentOf('native-package', catalog)).toBe(AGENTS.jiuwen);
    for (const agent of Object.values(AGENTS)) expect(agentOf(agent.template, catalog)).toBe(agent);
  });

  it('enables the picker only after catalog confirmation', async () => {
    const render = () => renderToStaticMarkup(<DeploymentToolbar ensureSession={async () => null} agentTemplateName="native" />);
    expect(render()).toBe('');
    useAgentCatalogStore.setState({ catalog });
    expect(render()).toContain('picker');
    expect(await composerAvailable('native')).toBe(true);
    expect(await composerAvailable('external')).toBe(false);
  });
});
