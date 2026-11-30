// What the page needs from "the backend": one request call and one stream call.
// In Swarm both go through the kb-onto plugin backend (rpc.ts / stream.ts);
// with ?mock=1 an in-memory implementation of the two contracts answers instead.

export type Service = 'hub' | 'data';
export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
export type Query = Record<string, string | number | boolean | undefined | null>;

export type ApiRequest = {
  service: Service;
  method: Method;
  path: string;
  query?: Query;
  body?: unknown;
  if_match?: string;
};

export type ApiResponse = {
  status: number;
  body: unknown;
  headers?: Record<string, string | undefined>;
};

export type StreamHandlers = {
  event: (seq: number, event: string, data: unknown) => void;
  end?: () => void;
  error?: (code: string, message: string) => void;
};

export type Subscription = { service: Service; path: string; query?: Query; after?: number };

export interface Transport {
  request(req: ApiRequest): Promise<ApiResponse>;
  // other plugin methods (`plugin.kb_onto.<method>`), e.g. whoami, rsi_start
  call<T>(method: string, params: Record<string, unknown>): Promise<T>;
  // returns an unsubscribe function
  subscribe(sub: Subscription, on: StreamHandlers): () => void;
}

export class ApiError extends Error {
  code: string;
  status: number;
  detail: unknown;
  constructor(code: string, message: string, status: number, detail?: unknown) {
    super(message);
    this.code = code;
    this.status = status;
    this.detail = detail;
  }
}

type ErrorBody = { error?: { code?: string; message?: string; detail?: unknown } };

// contracts §2: errors are {"error": {"code", "message"}}
export function toApiError(res: ApiResponse): ApiError {
  const err = (res.body as ErrorBody | null)?.error;
  const code = err?.code ?? (res.status === 404 ? 'not_found' : res.status === 403 ? 'forbidden' : 'error');
  return new ApiError(code, err?.message ?? `请求失败（${res.status}）`, res.status, err?.detail);
}

// List endpoints are paginated ("响应带 total"); accept both a bare array and {items, total}.
export function asList<T>(body: unknown): T[] {
  if (Array.isArray(body)) return body as T[];
  const items = (body as { items?: unknown } | null)?.items;
  return Array.isArray(items) ? (items as T[]) : [];
}
