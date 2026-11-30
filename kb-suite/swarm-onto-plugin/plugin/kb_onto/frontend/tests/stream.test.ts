// The plugin socket client: subscribe frames, resume after a reconnect, give up on refusals, retry otherwise.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/services/webClient', () => ({ webRequest: vi.fn() }));

class Socket {
  static all: Socket[] = [];
  sent: Array<Record<string, unknown>> = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  constructor(public url: string) {
    Socket.all.push(this);
  }
  send(text: string) {
    this.sent.push(JSON.parse(text));
  }
  frame(data: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(data) });
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.resetModules();
  Socket.all = [];
  const store = new Map([['jiuwenswarm.auth.sessionId', 'sess-x']]);
  vi.stubGlobal('window', {
    setTimeout, clearTimeout, setInterval, clearInterval,
    location: { protocol: 'https:', host: 'swarm.example.org' },
    localStorage: { getItem: (key: string) => store.get(key) ?? null },
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function client() {
  const mod = await import('../stream');
  mod.setSocketFactory((url) => new Socket(url) as unknown as WebSocket);
  return mod.streams();
}

describe('plugin socket client', () => {
  it('opens one socket with the login session and subscribes once it is open', async () => {
    const streams = await client();
    const events: unknown[] = [];
    streams.subscribe('hub', '/v1/runs/r1/cards/events', { onEvent: (event) => events.push(event) });
    streams.subscribe('data', '/v1/jobs/j1/events', { onEvent: () => undefined }, { query: { x: '1' } });
    expect(Socket.all).toHaveLength(1);
    const socket = Socket.all[0];
    expect(socket.url).toBe('wss://swarm.example.org/ws/plugins/kb-onto?auth_session=sess-x');
    expect(socket.sent).toEqual([]);
    socket.onopen?.();
    expect(socket.sent).toEqual([
      { type: 'subscribe', id: 's1', service: 'hub', path: '/v1/runs/r1/cards/events' },
      { type: 'subscribe', id: 's2', service: 'data', path: '/v1/jobs/j1/events', query: { x: '1' } },
    ]);
    socket.frame({ type: 'event', id: 's1', seq: 4, event: 'card', data: { card_id: 'c' } });
    expect(events).toEqual([{ seq: 4, event: 'card', data: { card_id: 'c' } }]);
  });

  it('resumes after the last event when the socket comes back', async () => {
    const streams = await client();
    streams.subscribe('hub', '/v1/runs/r1/events', { onEvent: () => undefined });
    const first = Socket.all[0];
    first.onopen?.();
    first.frame({ type: 'event', id: 's1', seq: 7, event: 'state', data: {} });
    first.onclose?.();
    vi.advanceTimersByTime(600);
    const second = Socket.all[1];
    second.onopen?.();
    expect(second.sent).toEqual([{ type: 'subscribe', id: 's1', service: 'hub', path: '/v1/runs/r1/events', after: 7 }]);
  });

  it('stops on a refusal, retries a stream that broke, and unsubscribes', async () => {
    const streams = await client();
    const errors: string[] = [];
    let ended = false;
    streams.subscribe('hub', '/v1/runs/r1/events', { onEvent: () => undefined, onError: (code) => errors.push(code) });
    const stop = streams.subscribe('hub', '/v1/runs/r2/events', { onEvent: () => undefined, onEnd: () => { ended = true; } });
    const socket = Socket.all[0];
    socket.onopen?.();
    socket.frame({ type: 'error', id: 's1', code: 'forbidden', message: 'no' });
    expect(errors).toEqual(['forbidden']);
    socket.frame({ type: 'error', id: 's2', code: 'unavailable', message: 'gone' });
    vi.advanceTimersByTime(1100);
    expect(socket.sent.at(-1)).toEqual({ type: 'subscribe', id: 's2', service: 'hub', path: '/v1/runs/r2/events' });
    stop();
    expect(socket.sent.at(-1)).toEqual({ type: 'unsubscribe', id: 's2' });
    socket.frame({ type: 'end', id: 's2' });
    expect(ended).toBe(false);
  });
});
