export async function api(path, body) {
  const opts = body !== undefined
    ? {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Console-Request': '1' },
        body: JSON.stringify(body),
      }
    : {};
  const resp = await fetch(`/api/${path}`, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `请求失败（HTTP ${resp.status}）`);
  }
  return data;
}
