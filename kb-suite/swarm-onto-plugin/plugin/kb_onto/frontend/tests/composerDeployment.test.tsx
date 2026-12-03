// Synthetic deployment responses: optional services must not affect ordinary task composition.
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ request: vi.fn(), before: vi.fn(), toolbar: vi.fn(), chips: vi.fn() }));
vi.mock('../hostAdapter', () => ({ pluginRequest: mocks.request }));
vi.mock('../AgentSettings', () => ({ AGENT_SETTINGS_CHANGED: 'settings-changed' }));
vi.mock('../composer/context', () => ({ beforeFirstMessage: mocks.before }));
vi.mock('../composer/Toolbar', () => ({
  TaskInputToolbar: () => { mocks.toolbar(); return <span>toolbar</span>; },
  TaskInputChips: () => { mocks.chips(); return <span>chips</span>; },
}));

beforeEach(() => {
  vi.resetModules();
  vi.clearAllMocks();
});

describe('partial deployment composer', () => {
  it('does not mount context readers or save picks without onto-hub', async () => {
    mocks.request.mockResolvedValue({ ontology_enabled: false });
    const module = await import('../composer/deployment');
    await module.composerAvailable();
    expect(renderToStaticMarkup(<module.DeploymentToolbar ensureSession={async () => null} sessionId="session_demo" />)).toBe('');
    expect(renderToStaticMarkup(<module.DeploymentChips sessionId="session_demo" />)).toBe('');
    await module.deploymentBeforeFirstMessage({ sessionId: 'session_demo' });
    expect(mocks.toolbar).not.toHaveBeenCalled();
    expect(mocks.chips).not.toHaveBeenCalled();
    expect(mocks.before).not.toHaveBeenCalled();
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it('keeps all composer hooks when the service is enabled and shares the lookup', async () => {
    mocks.request.mockResolvedValue({ ontology_enabled: true });
    const module = await import('../composer/deployment');
    await Promise.all([module.composerAvailable(), module.composerAvailable()]);
    expect(renderToStaticMarkup(<module.DeploymentToolbar ensureSession={async () => null} />)).toContain('toolbar');
    expect(renderToStaticMarkup(<module.DeploymentChips />)).toContain('chips');
    const ctx = { sessionId: 'session_demo', agentTemplateName: 'deepanalyze' };
    await module.deploymentBeforeFirstMessage(ctx);
    expect(mocks.before).toHaveBeenCalledWith(ctx);
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it('leaves the ordinary composer usable if deployment settings cannot be read', async () => {
    mocks.request.mockRejectedValue(new Error('Synthetic unavailable response'));
    const module = await import('../composer/deployment');
    await expect(module.deploymentBeforeFirstMessage({ sessionId: 'session_demo' })).resolves.toBeUndefined();
    expect(mocks.before).not.toHaveBeenCalled();
  });
});
