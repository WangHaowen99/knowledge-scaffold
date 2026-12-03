// Picks before the conversation exists stay a draft in the page; they go to onto-hub when the host creates the
// conversation for its first message, under that session and before the message is sent.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const host = { fillComposer: vi.fn(), activeSessionId: vi.fn(() => null), openPackagePage: vi.fn() };
vi.mock('../hostAdapter', () => host);
const call = vi.fn();
vi.mock('../api', () => ({ call, seg: encodeURIComponent, ApiError: class extends Error {} }));
vi.stubGlobal('window', { dispatchEvent: () => true });
vi.stubGlobal('CustomEvent', class { constructor(public type: string) {} });

const context = await import('../composer/context');
const { AGENTS } = await import('../agents');

const KB = { kb_id: 'kb_ops', name: '换热站运维知识库', folder: { path: '检修记录 2025', name: '检修记录 2025' } };

beforeEach(() => {
  context.resetContexts();
  call.mockReset();
  call.mockImplementation(async (_target: string, _method: string, _path: string, init: { body: unknown }) =>
    ({ status: 200, body: init.body }));
});

describe('draft picks', () => {
  it('a pick before the conversation exists opens nothing and calls nobody', async () => {
    expect(await context.update(undefined, AGENTS.da, { kbs: [KB] })).toBeNull();
    expect(call).not.toHaveBeenCalled();
    expect(context.peekContext(undefined, AGENTS.da).kbs).toEqual([KB]);
  });

  it('goes to the new session before the first message, for the agent that conversation runs on', async () => {
    await context.update(undefined, AGENTS.consume, { kbs: [KB] });
    await context.update(undefined, AGENTS.model, { kbs: [{ kb_id: 'kb_other', name: '别的库' }] });
    await context.beforeFirstMessage({ sessionId: 'web_1', agentTemplateName: 'kb-consumer' });
    expect(call).toHaveBeenCalledTimes(1);
    expect(call).toHaveBeenCalledWith('hub', 'PUT', '/v1/sessions/web_1/context',
      { body: { agent: 'consumer', kbs: [KB], package: null, connectors: [] } });
    expect(context.peekContext('web_1', AGENTS.consume).kbs).toEqual([KB]);
    // the draft is used up; the other agent's draft stays
    expect(context.peekContext(undefined, AGENTS.consume).kbs).toEqual([]);
    expect(context.peekContext(undefined, AGENTS.model).kbs).toHaveLength(1);
  });

  it('Jiuwen (no expert) has its draft stored as a native session', async () => {
    await context.update(undefined, AGENTS.jiuwen, { kbs: [KB] });
    await context.beforeFirstMessage({ sessionId: 'web_2' });
    expect(call.mock.calls[0][3]).toEqual({ body: { agent: null, kbs: [KB], package: null, connectors: [] } });
  });

  it('nothing picked, nothing stored; an expert of someone else is left alone', async () => {
    await context.beforeFirstMessage({ sessionId: 'web_3', agentTemplateName: 'kb-consumer' });
    await context.update(undefined, AGENTS.jiuwen, { kbs: [KB] });
    await context.beforeFirstMessage({ sessionId: 'web_4', agentTemplateName: 'someone-elses-expert' });
    expect(call).not.toHaveBeenCalled();
  });

  it('a pick in an existing conversation is stored right away', async () => {
    expect(await context.update('web_5', AGENTS.da, { kbs: [KB] })).toBe('web_5');
    expect(call).toHaveBeenCalledWith('hub', 'PUT', '/v1/sessions/web_5/context',
      { body: { agent: null, kbs: [KB], package: null, connectors: [] } });
  });
});
