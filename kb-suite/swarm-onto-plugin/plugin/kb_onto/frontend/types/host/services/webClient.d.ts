// Swarm's RPC client (src/services/webClient.ts): resolves with the response payload, rejects with an Error
// that carries `code` and `payload`.
export interface WebRequestOptions {
  timeoutMs?: number;
}

export declare function webRequest<T = unknown>(
  method: string,
  params?: Record<string, unknown>,
  options?: WebRequestOptions,
): Promise<T>;
