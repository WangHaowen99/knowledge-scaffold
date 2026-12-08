// Calls to onto-hub, onto-data and kb-gateway through the plugin backend (plugin.kb_onto.request).
import { pluginRequest } from './hostAdapter';
import type { HostError } from './hostAdapter';

export type Service = 'hub' | 'data' | 'kb';
export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
export type Query = Record<string, string | number | boolean | Array<string | number> | undefined>;

export interface Reply<T> {
  status: number;
  body: T;
  headers: Record<string, string>;
}

export class ApiError extends Error {
  code: string;
  status: number;
  constructor(code: string, message: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

/** A path segment from an ID; refuses what would leave the segment (the backend refuses it too). */
export function seg(value: string): string {
  if (!value || value === '.' || value === '..' || /[/?#%\\]/.test(value)) {
    throw new ApiError('bad_request', `不合法的标识：${value}`, 400);
  }
  return value;
}

function errorOf(body: unknown, status: number): ApiError {
  const error = (body as { error?: { code?: string; message?: string } } | null)?.error;
  return new ApiError(error?.code || 'unavailable', error?.message || `请求失败（${status}）`, status);
}

/** The service's answer, whatever its status; plugin-side refusals (path, trust, reachability) throw. */
export async function call<T>(service: Service, method: Method, path: string,
  options: { query?: Query; body?: unknown; ifMatch?: string } = {}): Promise<Reply<T>> {
  const params: Record<string, unknown> = { service, method, path };
  if (options.query) params.query = options.query;
  if (options.body !== undefined) params.body = options.body;
  if (options.ifMatch) params.if_match = options.ifMatch;
  try {
    return await pluginRequest<Reply<T>>('plugin.kb_onto.request', params);
  } catch (raw) {
    const err = raw as HostError;
    const status = (err.payload as { status?: number } | undefined)?.status ?? 503;
    throw new ApiError(err.code || 'unavailable', err.message || '请求失败', status);
  }
}

/** The body of a successful answer; an error answer throws its `{error: {code, message}}`. */
export async function ask<T>(service: Service, method: Method, path: string,
  options: { query?: Query; body?: unknown; ifMatch?: string } = {}): Promise<T> {
  const reply = await call<T>(service, method, path, options);
  if (reply.status >= 400) throw errorOf(reply.body, reply.status);
  return reply.body;
}

export const hubGet = <T>(path: string, query?: Query) => ask<T>('hub', 'GET', path, { query });
