// The real transport: the kb-onto plugin backend in the Swarm gateway.
//
// Requests: the page opens its own connection to the host's `/ws` (same origin,
// login session from `localStorage['jiuwenswarm.auth.sessionId']`) and calls
// `plugin.kb_onto.request` with `{service, method, path, query, body, if_match}`;
// the backend answers `{status, body, headers}` (interfaces §2).
//
// Streams: the plugin's own route `/ws/plugins/kb-onto`. The page sends
// `{type:'subscribe', id, service, path, query, after}`, the backend forwards the
// SSE stream as `{type:'event', id, seq, event, data}` and ends with
// `{type:'end'|'error', id}`. After a reconnect every live subscription is sent
// again with `after` = the last seq seen, so nothing is lost or repeated.

import type { ApiRequest, ApiResponse, StreamHandlers, Subscription, Transport } from './transport.ts';
import { ApiError } from './transport.ts';

const METHOD_PREFIX = 'plugin.kb_onto.';
const STREAM_PATH = '/ws/plugins/kb-onto';
const AUTH_SESSION_KEY = 'jiuwenswarm.auth.sessionId';

type Pending = { resolve: (v: unknown) => void; reject: (e: unknown) => void; timer: number };
type ResFrame = { type?: string; id?: string; ok?: boolean; payload?: unknown; error?: string; code?: string };
type StreamFrame = { type?: string; id?: string; seq?: number; event?: string; data?: unknown; code?: string; message?: string };

/** A `res` frame: the host's channel puts the method's answer in `payload` as it is ({status, body, headers}). */
export function settle(msg: ResFrame): { ok: true; value: unknown } | { ok: false; error: ApiError } {
  if (msg.ok) return { ok: true, value: msg.payload };
  const status = (msg.payload as { status?: unknown } | undefined)?.status;
  return { ok: false, error: new ApiError(msg.code ?? 'error', msg.error ?? '请求失败', typeof status === 'number' ? status : 502) };
}

function wsBase(): string {
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
  return `${proto}://${window.location.host}`;
}

function authQuery(): string {
  try {
    const session = window.localStorage.getItem(AUTH_SESSION_KEY);
    return session ? `?${new URLSearchParams({ auth_session: session })}` : '';
  } catch {
    return ''; // storage blocked: the host's cookie still identifies the browser
  }
}

// A WebSocket that reconnects with backoff and queues frames while it is down.
class Socket {
  private ws: WebSocket | null = null;
  private queue: string[] = [];
  private retry = 0;
  private readonly url: () => string;
  private readonly onFrame: (frame: unknown) => void;
  private readonly onOpen: () => void;
  private readonly onClose: () => void;

  constructor(url: () => string, onFrame: (f: unknown) => void, onOpen: () => void, onClose: () => void) {
    this.url = url;
    this.onFrame = onFrame;
    this.onOpen = onOpen;
    this.onClose = onClose;
    this.open();
  }

  private open(): void {
    const ws = new WebSocket(this.url());
    this.ws = ws;
    ws.onopen = () => {
      this.retry = 0;
      this.onOpen();
      for (const msg of this.queue.splice(0)) ws.send(msg);
    };
    ws.onmessage = (event) => {
      try {
        this.onFrame(JSON.parse(String(event.data)));
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = () => {
      this.onClose();
      window.setTimeout(() => this.open(), Math.min(10000, 500 * 2 ** this.retry++));
    };
  }

  get isOpen(): boolean {
    return this.ws?.readyState === WebSocket.OPEN;
  }

  send(msg: unknown): void {
    const text = JSON.stringify(msg);
    if (this.isOpen) this.ws?.send(text);
    else this.queue.push(text);
  }

  // frames that only make sense on the current connection (resubscribe handles the rest)
  sendNow(msg: unknown): void {
    if (this.isOpen) this.ws?.send(JSON.stringify(msg));
  }
}

type LiveSub = { sub: Subscription; on: StreamHandlers; lastSeq: number };

export class PluginTransport implements Transport {
  private seq = 0;
  private pending = new Map<string, Pending>();
  private subs = new Map<string, LiveSub>();
  private rpc: Socket;
  private stream: Socket | null = null;

  constructor() {
    this.rpc = new Socket(
      () => `${wsBase()}/ws${authQuery()}`,
      (f) => this.onRes(f as ResFrame),
      () => undefined,
      () => this.failPending(),
    );
  }

  private nextId(prefix: string): string {
    this.seq += 1;
    return `${prefix}_${Date.now().toString(36)}_${this.seq}`;
  }

  private onRes(msg: ResFrame): void {
    if (msg.type !== 'res' || !msg.id) return;
    const entry = this.pending.get(msg.id);
    if (!entry) return;
    this.pending.delete(msg.id);
    window.clearTimeout(entry.timer);
    const settled = settle(msg);
    if (settled.ok) entry.resolve(settled.value);
    else entry.reject(settled.error);
  }

  private failPending(): void {
    for (const [id, entry] of this.pending) {
      window.clearTimeout(entry.timer);
      entry.reject(new ApiError('disconnected', '与插件后端的连接已断开', 503));
      this.pending.delete(id);
    }
  }

  call<T>(method: string, params: Record<string, unknown>, timeoutMs = 120000): Promise<T> {
    const id = this.nextId('kbo');
    const full = `${METHOD_PREFIX}${method}`;
    return new Promise<T>((resolve, reject) => {
      const timer = window.setTimeout(() => {
        this.pending.delete(id);
        reject(new ApiError('timeout', '请求超时', 504));
      }, timeoutMs);
      this.pending.set(id, { resolve: resolve as (v: unknown) => void, reject, timer });
      this.rpc.send({ type: 'req', id, method: full, params });
    });
  }

  async request(req: ApiRequest): Promise<ApiResponse> {
    const res = await this.call<ApiResponse>('request', req as unknown as Record<string, unknown>);
    return { status: res?.status ?? 502, body: res?.body ?? null, headers: res?.headers ?? {} };
  }

  private streamSocket(): Socket {
    if (!this.stream) {
      this.stream = new Socket(
        () => `${wsBase()}${STREAM_PATH}${authQuery()}`,
        (f) => this.onStream(f as StreamFrame),
        () => this.resubscribe(),
        () => undefined,
      );
    }
    return this.stream;
  }

  private resubscribe(): void {
    for (const [id, live] of this.subs) {
      this.stream?.sendNow({ type: 'subscribe', id, ...live.sub, after: live.lastSeq || live.sub.after });
    }
  }

  private onStream(msg: StreamFrame): void {
    const live = msg.id ? this.subs.get(msg.id) : undefined;
    if (!live || !msg.id) return;
    if (msg.type === 'event') {
      if (typeof msg.seq === 'number') {
        if (msg.seq <= live.lastSeq) return;
        live.lastSeq = msg.seq;
      }
      live.on.event(msg.seq ?? 0, msg.event ?? 'message', msg.data);
    } else if (msg.type === 'end') {
      this.subs.delete(msg.id);
      live.on.end?.();
    } else if (msg.type === 'error') {
      this.subs.delete(msg.id);
      live.on.error?.(msg.code ?? 'error', msg.message ?? '');
    }
  }

  subscribe(sub: Subscription, on: StreamHandlers): () => void {
    const id = this.nextId('sub');
    const socket = this.streamSocket();
    this.subs.set(id, { sub, on, lastSeq: sub.after ?? 0 });
    // queued while connecting; the open handler resubscribes everything anyway, so only send when open
    socket.sendNow({ type: 'subscribe', id, ...sub });
    return () => {
      if (this.subs.delete(id)) socket.sendNow({ type: 'unsubscribe', id });
    };
  }
}
