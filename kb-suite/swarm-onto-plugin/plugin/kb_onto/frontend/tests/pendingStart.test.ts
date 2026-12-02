// A start chosen on the 本体包 page: the package goes into the session context first (that makes the session),
// then the text into that session's composer; nothing is sent.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const host = { fillComposer: vi.fn(), activeSessionId: vi.fn(() => null), openPackagePage: vi.fn() };
vi.mock('../hostAdapter', () => host);
const call = vi.fn();
vi.mock('../api', () => ({ call, seg: encodeURIComponent, ApiError: class extends Error {} }));
vi.stubGlobal('window', { dispatchEvent: () => true });
vi.stubGlobal('CustomEvent', class { constructor(public type: string) {} });

const context = await import('../composer/context');
const { AGENTS } = await import('../agents');

beforeEach(() => {
  context.resetContexts();
  host.fillComposer.mockClear();
  call.mockReset();
});

describe('pending start', () => {
  it('chooses the package, then fills the composer of the session that made', async () => {
    const order: string[] = [];
    const update = vi.fn(async () => {
      order.push('package');
      return 'web_1';
    });
    host.fillComposer.mockImplementation(() => order.push('text'));
    context.setPendingStart('model', { package: { id: 'pkg_1', name: '换热站运维本体', version: '1.4.0' }, prompt: '补出处' });
    expect(await context.applyPendingStart(AGENTS.model, update)).toBe(true);
    expect(update).toHaveBeenCalledWith({ package: { id: 'pkg_1', name: '换热站运维本体', version: '1.4.0', mode: 'base' } });
    expect(host.fillComposer).toHaveBeenCalledWith('web_1', '补出处');
    expect(order).toEqual(['package', 'text']);
    // taken once
    expect(await context.applyPendingStart(AGENTS.model, update)).toBe(false);
  });

  it('fills the new conversation when the package cannot be looked up', async () => {
    call.mockRejectedValue(new Error('offline'));
    const update = vi.fn(async () => 'web_1');
    context.setPendingStart('model', { package: { id: 'pkg_1' }, prompt: '补出处' });
    await context.applyPendingStart(AGENTS.model, update);
    expect(update).not.toHaveBeenCalled();
    expect(host.fillComposer).toHaveBeenCalledWith(null, '补出处');
  });

  it('chooses the knowledge bases with the package, in one change', async () => {
    const update = vi.fn(async () => 'web_3');
    const kbs = [{ kb_id: 'kb_ops', name: '换热站运维知识库' }, { kb_id: 'kb_dev', name: '设备手册库' }];
    context.setPendingStart('model', { package: { id: 'pkg_1', name: '包', version: '1.3.0' }, kbs, prompt: '补出处' });
    await context.applyPendingStart(AGENTS.model, update);
    expect(update).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenCalledWith({ package: { id: 'pkg_1', name: '包', version: '1.3.0', mode: 'base' }, kbs });
    expect(host.fillComposer).toHaveBeenCalledWith('web_3', '补出处');
  });

  it('the knowledge bases still go when the package cannot be looked up', async () => {
    call.mockRejectedValue(new Error('offline'));
    const update = vi.fn(async () => 'web_4');
    const kbs = [{ kb_id: 'kb_ops', name: '换热站运维知识库' }];
    context.setPendingStart('model', { package: { id: 'pkg_1' }, kbs, prompt: '补出处' });
    await context.applyPendingStart(AGENTS.model, update);
    expect(update).toHaveBeenCalledWith({ kbs });
    expect(host.fillComposer).toHaveBeenCalledWith('web_4', '补出处');
  });

  it('a package alone leaves the composer as it is', async () => {
    context.setPendingStart('consume', { package: { id: 'pkg_1', name: '包', version: '1.3.0' } });
    await context.applyPendingStart(AGENTS.consume, vi.fn(async () => 'web_2'));
    expect(host.fillComposer).not.toHaveBeenCalled();
  });
});
