// Picks before the conversation exists stay a draft in the page; they are saved when the host creates the
// conversation for its first message, under that session and before the message is sent.
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useAgentCatalogStore } from '../dev/fakeHost/stores/agentCatalogStore';

const host = { fillComposer: vi.fn(), activeSessionId: vi.fn(() => null), openPackagePage: vi.fn(), pluginRequest: vi.fn() };
vi.mock('../hostAdapter', () => host);
const call = vi.fn();
vi.mock('../api', () => ({ call, seg: encodeURIComponent, ApiError: class extends Error {} }));
vi.stubGlobal('window', { dispatchEvent: () => true });
vi.stubGlobal('CustomEvent', class { constructor(public type: string) {} });

const context = await import('../composer/context');
const { AGENTS } = await import('../agents');

const KB = { kb_id: 'kb_demo', name: '示例知识库', folder: { path: 'example', name: '示例目录' } };

beforeEach(() => {
  context.resetContexts();
  call.mockReset();
  call.mockImplementation(async (_target: string, _method: string, _path: string, init: { body: unknown }) =>
    ({ status: 200, body: init.body }));
  host.pluginRequest.mockReset();
  host.pluginRequest.mockImplementation(async (_method: string, params: { body?: { kbs: unknown[] } }) =>
    ({ status: 200, body: { agent: null, kbs: params.body?.kbs ?? [], package: null, connectors: [] }, headers: {} }));
});

describe('draft picks', () => {
  it('saves multiple knowledge choices before the first message and restores them on reload', async () => {
    const selected = [KB, { kb_id: 'synthetic_kb_second', name: '示例知识库 B' }];
    await context.update(undefined, AGENTS.da, { kbs: selected });
    await context.beforeFirstMessage({ sessionId: 'synthetic_multi', agentTemplateName: 'deepanalyze' });
    expect(host.pluginRequest).toHaveBeenLastCalledWith('plugin.kb_onto.knowledge_context',
      { session_id: 'synthetic_multi', method: 'PUT', body: { kbs: selected } });
    context.resetContexts();
    host.pluginRequest.mockResolvedValueOnce({ status: 200, body: { kbs: selected }, headers: {} });
    await context.loadContext('synthetic_multi', AGENTS.da);
    expect(context.peekContext('synthetic_multi', AGENTS.da).kbs).toEqual(selected);
  });

  it('a pick before the conversation exists opens nothing and calls nobody', async () => {
    expect(await context.update(undefined, AGENTS.da, { kbs: [KB] })).toBeNull();
    expect(call).not.toHaveBeenCalled();
    expect(host.pluginRequest).not.toHaveBeenCalled();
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
    expect(host.pluginRequest).toHaveBeenCalledWith('plugin.kb_onto.knowledge_context',
      { session_id: 'web_2', method: 'PUT', body: { kbs: [KB] } });
    expect(call).not.toHaveBeenCalled();
  });

  it('shares the Jiuwen draft across native experts but not external engines', async () => {
    useAgentCatalogStore.setState({ catalog: [
      { id: 'native' }, { id: 'external', runtime: { provider_name: 'other' } },
    ] });
    try {
      await context.update(undefined, AGENTS.jiuwen, { kbs: [KB] });
      await context.beforeFirstMessage({ sessionId: 'other', agentTemplateName: 'external' });
      expect(host.pluginRequest).not.toHaveBeenCalled();
      await context.beforeFirstMessage({ sessionId: 'session_native', agentTemplateName: 'native' });
      expect(host.pluginRequest).toHaveBeenCalledWith('plugin.kb_onto.knowledge_context',
        { session_id: 'session_native', method: 'PUT', body: { kbs: [KB] } });
    } finally {
      useAgentCatalogStore.setState({ catalog: null });
    }
  });

  it('nothing picked, nothing stored; an expert of someone else is left alone', async () => {
    await context.beforeFirstMessage({ sessionId: 'web_3', agentTemplateName: 'kb-consumer' });
    await context.update(undefined, AGENTS.jiuwen, { kbs: [KB] });
    await context.beforeFirstMessage({ sessionId: 'web_4', agentTemplateName: 'someone-elses-expert' });
    expect(call).not.toHaveBeenCalled();
    expect(host.pluginRequest).not.toHaveBeenCalled();
  });

  it('a pick in an existing conversation is stored right away', async () => {
    expect(await context.update('web_5', AGENTS.da, { kbs: [KB] })).toBe('web_5');
    expect(host.pluginRequest).toHaveBeenCalledWith('plugin.kb_onto.knowledge_context',
      { session_id: 'web_5', method: 'PUT', body: { kbs: [KB] } });
    expect(call).not.toHaveBeenCalled();
  });

  it('saves the DeepAnalyze draft before its first message without contacting onto-hub', async () => {
    await context.update(undefined, AGENTS.da, { kbs: [KB] });
    await context.beforeFirstMessage({ sessionId: 'web_da', agentTemplateName: 'deepanalyze' });
    expect(host.pluginRequest).toHaveBeenCalledWith('plugin.kb_onto.knowledge_context',
      { session_id: 'web_da', method: 'PUT', body: { kbs: [KB] } });
    expect(context.peekContext('web_da', AGENTS.da).kbs).toEqual([KB]);
    expect(call).not.toHaveBeenCalled();
  });

  it('keeps standalone and ontology caches separate when the session route changes', async () => {
    const pkg = { id: 'package_demo', name: '示例本体包', version: '1', mode: 'locked' as const };
    call.mockResolvedValue({ status: 200, body: { agent: 'consumer', kbs: [], package: pkg, connectors: [], locked: true } });
    host.pluginRequest.mockResolvedValue({ status: 200, body: { agent: null, kbs: [KB], package: null, connectors: [] } });
    await context.loadContext('web_routes', AGENTS.consume);
    await context.loadContext('web_routes', AGENTS.da);
    expect(context.peekContext('web_routes', AGENTS.consume)).toMatchObject({ package: pkg, locked: true });
    expect(context.peekContext('web_routes', AGENTS.da)).toMatchObject({ kbs: [KB], package: null });
    expect(call).toHaveBeenCalledWith('hub', 'GET', '/v1/sessions/web_routes/context', {});
    expect(host.pluginRequest).toHaveBeenCalledWith('plugin.kb_onto.knowledge_context', { session_id: 'web_routes', method: 'GET' });
  });

  it('persists removal of the final knowledge choice and reloads the empty selection', async () => {
    await context.update('web_empty', AGENTS.da, { kbs: [KB] });
    await context.update('web_empty', AGENTS.da, { kbs: [] });
    expect(host.pluginRequest).toHaveBeenLastCalledWith('plugin.kb_onto.knowledge_context',
      { session_id: 'web_empty', method: 'PUT', body: { kbs: [] } });
    context.resetContexts();
    await context.loadContext('web_empty', AGENTS.da);
    expect(context.peekContext('web_empty', AGENTS.da).kbs).toEqual([]);
    expect(call).not.toHaveBeenCalled();
  });

  it('keeps a modeling package context on onto-hub and honors its locked change refusal', async () => {
    const pkg = { id: 'package_demo', name: '示例本体包', version: '1', mode: 'base' as const };
    call.mockResolvedValueOnce({ status: 200, body: { agent: 'modeling', kbs: [KB], package: pkg, connectors: [], locked: true } });
    await context.loadContext('web_model', AGENTS.model);
    call.mockResolvedValueOnce({ status: 409, body: { error: { message: 'locked' } } });
    await context.update('web_model', AGENTS.model, { package: null });
    expect(context.peekContext('web_model', AGENTS.model)).toMatchObject({ package: pkg, locked: true });
    expect(call).toHaveBeenLastCalledWith('hub', 'PUT', '/v1/sessions/web_model/context',
      { body: { agent: 'modeling', kbs: [KB], package: null, connectors: [] } });
    expect(host.pluginRequest).not.toHaveBeenCalled();
  });
});
