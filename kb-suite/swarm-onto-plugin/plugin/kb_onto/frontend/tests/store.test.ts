// Card store: newer revisions win, events before the card is loaded are kept, actions update the card.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const webRequest = vi.fn();
vi.mock('@/services/webClient', () => ({ webRequest: (...args: unknown[]) => webRequest(...args) }));

const store = await import('../cards/store');

const card = (rev: number, state: Record<string, unknown> = {}) => ({
  card_id: 'crd_1', run_id: 'run_1', type: 'publish', rev, state, actions: [{ id: 'publish', enabled: true }, { id: 'x', enabled: false }],
});

beforeEach(() => {
  store.resetStore();
  webRequest.mockReset();
});

describe('card store', () => {
  it('keeps the newest revision and the clock of the first sight', () => {
    store.putCard(card(2, { published: false }), 'get');
    const first = store.cardView('crd_1').clock;
    store.putCard(card(1, { published: true }), 'event');
    expect(store.cardView('crd_1').card?.state).toEqual({ published: false });
    store.putCard(card(3, { published: true }), 'event');
    expect(store.cardView('crd_1').card?.rev).toBe(3);
    expect(store.cardView('crd_1').clock).toBe(first);
  });

  it('reads action switches', () => {
    expect(store.actionEnabled(card(1), 'publish')).toBe(true);
    expect(store.actionEnabled(card(1), 'x')).toBe(false);
    expect(store.actionEnabled(card(1), 'missing')).toBe(false);
  });

  it('runs an action and keeps the card it returns', async () => {
    webRequest.mockResolvedValue({ status: 200, body: card(3, { published: true }), headers: {} });
    await store.act('crd_1', 'publish');
    expect(webRequest).toHaveBeenCalledWith('plugin.kb_onto.request',
      { service: 'hub', method: 'POST', path: '/v1/cards/crd_1/actions/publish', body: {} }, { timeoutMs: 70000 });
    await store.act('crd_1', 'select', { option_id: 'a' });
    expect(webRequest.mock.calls[1][1]).toMatchObject({ body: { args: { option_id: 'a' } } });
  });

  it('refuses an action the service refused', async () => {
    webRequest.mockResolvedValue({ status: 403, body: { error: { code: 'forbidden', message: '要 onto:write' } }, headers: {} });
    await expect(store.act('crd_1', 'publish')).rejects.toMatchObject({ code: 'forbidden' });
  });

  it('caches evidence and forgets a failed fetch', async () => {
    webRequest.mockResolvedValueOnce({ status: 404, body: { error: { code: 'not_found', message: '没有' } }, headers: {} });
    await expect(store.loadEvidence('ev-1')).rejects.toMatchObject({ code: 'not_found' });
    webRequest.mockResolvedValue({ status: 200, body: { kind: 'rule', title: '规则' }, headers: {} });
    await store.loadEvidence('ev-1');
    await store.loadEvidence('ev-1');
    expect(webRequest).toHaveBeenCalledTimes(2);
  });

  it('an answer without times is fresh only while it is being written', () => {
    store.putCard({ ...card(1, { streaming: false }), card_id: 'a1', type: 'answer' }, 'get');
    store.putCard({ ...card(1, { streaming: true }), card_id: 'a2', type: 'answer' }, 'get');
    expect(store.cardView('a1').clock?.live).toBe(false);
    expect(store.cardView('a2').clock?.live).toBe(true);
  });
});
