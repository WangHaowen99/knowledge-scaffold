// Server-sent event streams through the plugin socket /ws/plugins/kb-onto. One socket per page; each
// subscription remembers the last event number and resumes from there after a reconnect.
import { pluginSocketUrl } from './hostAdapter';
import type { Service } from './api';

export const SOCKET_PATH = '/ws/plugins/kb-onto';
const PERMANENT = new Set(['forbidden', 'not_found', 'bad_request', 'trust_refused', 'auth_required']);

export interface StreamEvent {
  seq: number | null;
  event: string;
  data: unknown;
}

export interface StreamHandlers {
  onEvent(event: StreamEvent): void;
  /** the service ended the stream */
  onEnd?(): void;
  /** a refusal that resubscribing will not cure */
  onError?(code: string, message: string): void;
}

interface Subscription {
  id: string;
  service: Service;
  path: string;
  query?: Record<string, string>;
  after: number | null;
  handlers: StreamHandlers;
  retry: number;
  timer?: number;
}

type SocketFactory = (url: string) => WebSocket;
let makeSocket: SocketFactory = (url) => new WebSocket(url);

/** Test and preview seam. */
export function setSocketFactory(factory: SocketFactory): void {
  makeSocket = factory;
}

class StreamClient {
  private ws: WebSocket | null = null;
  private open = false;
  private subs = new Map<string, Subscription>();
  private seq = 0;
  private reconnects = 0;

  subscribe(service: Service, path: string, handlers: StreamHandlers,
    options: { after?: number | null; query?: Record<string, string> } = {}): () => void {
    this.seq += 1;
    const sub: Subscription = {
      id: `s${this.seq}`, service, path, query: options.query, after: options.after ?? null, handlers, retry: 0,
    };
    this.subs.set(sub.id, sub);
    this.ensure();
    if (this.open) this.send(sub);
    return () => this.unsubscribe(sub.id);
  }

  private unsubscribe(id: string): void {
    const sub = this.subs.get(id);
    if (!sub) return;
    window.clearTimeout(sub.timer);
    this.subs.delete(id);
    if (this.open) this.ws?.send(JSON.stringify({ type: 'unsubscribe', id }));
  }

  private send(sub: Subscription): void {
    const msg: Record<string, unknown> = { type: 'subscribe', id: sub.id, service: sub.service, path: sub.path };
    if (sub.after != null) msg.after = sub.after;
    if (sub.query) msg.query = sub.query;
    this.ws?.send(JSON.stringify(msg));
  }

  private ensure(): void {
    if (this.ws) return;
    const ws = makeSocket(pluginSocketUrl(SOCKET_PATH));
    this.ws = ws;
    ws.onopen = () => {
      this.open = true;
      this.reconnects = 0;
      for (const sub of this.subs.values()) this.send(sub);
    };
    ws.onmessage = (event) => this.receive(String(event.data));
    ws.onclose = () => {
      this.ws = null;
      this.open = false;
      if (this.subs.size === 0) return;
      const delay = Math.min(15000, 500 * 2 ** this.reconnects++);
      window.setTimeout(() => this.ensure(), delay);
    };
  }

  private receive(text: string): void {
    let frame: { type?: string; id?: string; seq?: number | null; event?: string; data?: unknown;
      code?: string; message?: string };
    try {
      frame = JSON.parse(text);
    } catch {
      return;
    }
    const sub = frame.id ? this.subs.get(frame.id) : undefined;
    if (!sub) return;
    if (frame.type === 'event') {
      if (typeof frame.seq === 'number') sub.after = frame.seq;
      sub.retry = 0;
      sub.handlers.onEvent({ seq: frame.seq ?? null, event: frame.event || 'message', data: frame.data });
    } else if (frame.type === 'end') {
      this.subs.delete(sub.id);
      sub.handlers.onEnd?.();
    } else if (frame.type === 'error') {
      this.failed(sub, frame.code || 'unavailable', frame.message || '事件流出错');
    }
  }

  private failed(sub: Subscription, code: string, message: string): void {
    if (PERMANENT.has(code)) {
      this.subs.delete(sub.id);
      sub.handlers.onError?.(code, message);
      return;
    }
    const delay = Math.min(30000, 1000 * 2 ** sub.retry++);
    sub.timer = window.setTimeout(() => {
      if (this.subs.has(sub.id) && this.open) this.send(sub);
    }, delay);
  }
}

let client: StreamClient | null = null;

export function streams(): StreamClient {
  client ??= new StreamClient();
  return client;
}
