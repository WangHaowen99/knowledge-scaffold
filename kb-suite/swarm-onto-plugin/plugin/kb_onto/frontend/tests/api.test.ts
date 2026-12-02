// Calls through plugin.kb_onto.request: errors of the service and of the plugin become ApiError.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const webRequest = vi.fn();
// a refusal is answered by a plain function: a spy that returns a rejected promise trips vitest's tracking
let refuse: Error | null = null;
vi.mock('@/services/webClient', () => ({
  webRequest: (...args: unknown[]) => (refuse ? Promise.reject(refuse) : webRequest(...args)),
}));

const { ApiError, ask, call, seg } = await import('../api');

beforeEach(() => {
  webRequest.mockReset();
  refuse = null;
});

describe('api', () => {
  it('sends service, method, path and options to the plugin RPC', async () => {
    webRequest.mockResolvedValue({ status: 200, body: { ok: 1 }, headers: {} });
    await call('hub', 'PUT', '/v1/sessions/s1/context', { body: { kbs: [] }, ifMatch: '"r1"', query: { a: 1 } });
    expect(webRequest).toHaveBeenCalledWith('plugin.kb_onto.request',
      { service: 'hub', method: 'PUT', path: '/v1/sessions/s1/context', body: { kbs: [] }, if_match: '"r1"', query: { a: 1 } },
      { timeoutMs: 70000 });
  });

  it('turns an error answer into ApiError with the service code', async () => {
    webRequest.mockResolvedValue({ status: 409, body: { error: { code: 'conflict', message: '版本已锁定' } }, headers: {} });
    await expect(ask('hub', 'PUT', '/v1/x')).rejects.toMatchObject({ code: 'conflict', status: 409, message: '版本已锁定' });
  });

  it('turns a plugin refusal into ApiError with its status', async () => {
    const refusal = Object.assign(new Error('hub 不开放 /v1/x'), { code: 'forbidden', payload: { status: 403 } });
    refuse = refusal;
    const err = await call('hub', 'GET', '/v1/x').then(() => null, (e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as InstanceType<typeof ApiError>).code).toBe('forbidden');
    expect((err as InstanceType<typeof ApiError>).status).toBe(403);
    expect((err as Error).message).toBe('hub 不开放 /v1/x');
  });

  it('refuses identifiers that would leave their path segment', () => {
    expect(seg('crd_1')).toBe('crd_1');
    expect(seg('object:补水泵')).toBe('object:补水泵');
    for (const bad of ['', '.', '..', 'a/b', 'a?b', 'a#b', 'a%2e', 'a\\b']) expect(() => seg(bad)).toThrow(ApiError);
  });
});
