// Preview stand-in for Swarm's RPC client: plugin.kb_onto.request goes to the in-page fake services.
import { fakeRequest } from '../../fakeHub';

export async function webRequest<T>(method: string, params?: Record<string, unknown>): Promise<T> {
  if (method !== 'plugin.kb_onto.request') throw Object.assign(new Error(`unknown method ${method}`), { code: 'BAD_REQUEST' });
  return fakeRequest(params || {}) as Promise<T>;
}
