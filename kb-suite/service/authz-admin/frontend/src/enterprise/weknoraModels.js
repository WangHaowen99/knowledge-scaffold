export const MASK = '******';

export function modelDraft(kind, entry) {
  return {
    name: entry.name,
    base_url: entry.base_url,
    provider: entry.provider || 'generic',
    api_key: entry.api_key ? MASK : '',
    ...(kind === 'embedding' && { dimension: String(entry.dimension || 1024) }),
  };
}

export function modelPayload(draft, entry) {
  return {
    ...(entry.model_id && { model_id: entry.model_id }),
    name: draft.name.trim(),
    base_url: draft.base_url.trim(),
    provider: draft.provider.trim(),
    api_key: draft.api_key,
    ...('dimension' in draft && { dimension: Number(draft.dimension) }),
  };
}

export function isModelDirty(kind, draft, entry) {
  return Object.entries(modelDraft(kind, entry)).some(([key, value]) => draft[key] !== value);
}

export function needsReindexWarning(draft, entry) {
  if (!('dimension' in draft)) return false;
  const current = modelPayload(modelDraft('embedding', entry), entry);
  const next = modelPayload(draft, entry);
  return ['name', 'base_url', 'provider', 'dimension'].some((field) => next[field] !== current[field]);
}

function validAddress(address) {
  if (!/^https?:\/\/[^/]/i.test(address) || /[\s\\?#\x00-\x1f]/.test(address)) return false;
  try {
    const url = new URL(address);
    return !address.split('/')[2].includes('@') && url.hostname && url.port !== '0';
  } catch {
    return false;
  }
}

export function validateModelDraft(draft, entry) {
  if (!draft.name.trim()) return '请填写模型名称。';
  if (!validAddress(draft.base_url.trim())) return '请输入 HTTP 或 HTTPS 地址，不能包含认证信息、查询参数或片段。';
  if (!draft.provider.trim()) return '请填写供应商或协议。';
  if ('dimension' in draft && (!/^\d+$/.test(draft.dimension.trim())
    || Number(draft.dimension) < 1 || Number(draft.dimension) > 65536)) {
    return '向量维度必须是 1 到 65536 之间的整数。';
  }
  if (draft.api_key === MASK && (!entry.configured || !entry.api_key)) {
    return '当前模型没有已保存的密钥，请输入新的 API Key，或留空使用无需密钥的服务。';
  }
  return '';
}

export function probeSummary(result) {
  const metrics = [];
  if (result.elapsed_ms != null) metrics.push(`耗时 ${result.elapsed_ms} ms`);
  if (result.dimension != null) metrics.push(`实测维度 ${result.dimension}`);
  const timing = metrics.length ? `（${metrics.join('，')}）` : '';
  if (result.ok) return '连通性验证通过' + timing;
  return '连通性验证失败' + timing + '：' + (result.error?.trim() || '请检查模型配置。');
}

export function modelErrorHint(error, saving) {
  if (error.code === 'model_test_failed') return '连通性验证未通过，原配置未更改。';
  if (saving && (!error.status || error.status >= 500)) return '原配置可能未更新，请刷新页面核对配置状态。';
  return '';
}
