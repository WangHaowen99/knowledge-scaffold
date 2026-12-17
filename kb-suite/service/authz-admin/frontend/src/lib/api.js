export class ApiError extends Error {
  constructor(status, message, code = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export async function apiFetch(path, options = {}) {
  const { method = 'GET', body, params, signal, bearer } = options;
  let url = path.startsWith('/api/') ? `.${path}` : path;
  if (params && typeof params === 'object') {
    const query = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && String(v).trim() !== '') {
        query.set(k, String(v));
      }
    }
    const qs = query.toString();
    if (qs) url += (url.includes('?') ? '&' : '?') + qs;
  }

  const headers = {};
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (method !== 'GET' && method !== 'HEAD') {
    headers['X-Admin-Request'] = '1';
  }
  let payload;
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }

  const resp = await fetch(url, {
    method,
    headers,
    body: payload,
    credentials: 'same-origin',
    ...(bearer && { mode: 'same-origin', redirect: 'error' }),
    signal,
  });

  let data = null;
  const contentType = resp.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    try {
      data = await resp.json();
    } catch {
      data = null;
    }
  }

  if (!resp.ok) {
    const msg =
      (data && (data.detail || data.error?.message)) ||
      `请求失败（HTTP ${resp.status}）`;
    const code = data?.error?.code || null;
    throw new ApiError(resp.status, msg, code);
  }
  return data;
}
