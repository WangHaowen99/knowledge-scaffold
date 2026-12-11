export type WeKnoraModelKind = 'chat' | 'embedding';

export interface WeKnoraModelEntry {
  model_id: string;
  name: string;
  base_url: string;
  provider: string;
  api_key: string;
  configured: boolean;
  dimension?: number;
}

export interface WeKnoraModelTestResult {
  ok: boolean;
  kind: WeKnoraModelKind;
  elapsed_ms: number;
  error: string | null;
  dimension: number | null;
  observations: Record<string, unknown>;
}

export interface WeKnoraModelSettingsData {
  chat: WeKnoraModelEntry;
  embedding: WeKnoraModelEntry;
  providers: string[];
  test_results?: Partial<Record<WeKnoraModelKind, WeKnoraModelTestResult>>;
}

export interface WeKnoraModelDraft {
  readonly kind: WeKnoraModelKind;
  /** Initial configuration status, retained for local masked-key validation. */
  readonly configured: boolean;
  name: string;
  base_url: string;
  provider: string;
  api_key: string;
  dimension: string;
}

export function draftFromEntry(kind: WeKnoraModelKind, entry: WeKnoraModelEntry): WeKnoraModelDraft {
  return {
    kind,
    configured: entry.configured,
    name: entry.name ?? '',
    base_url: entry.base_url ?? '',
    provider: entry.provider ?? 'generic',
    api_key: entry.api_key ?? '',
    dimension: String(entry.dimension || 1024),
  };
}

export function isModelDirty(kind: WeKnoraModelKind, draft: WeKnoraModelDraft, initial: WeKnoraModelEntry): boolean {
  const base = draftFromEntry(kind, initial);
  return draft.name !== base.name || draft.base_url !== base.base_url || draft.provider !== base.provider ||
    draft.api_key !== base.api_key || (kind === 'embedding' && draft.dimension !== base.dimension);
}

export function validateModelDraft(kind: WeKnoraModelKind, draft: WeKnoraModelDraft): string | null {
  if (!draft.name.trim()) return '请填写模型名称';
  if (!draft.base_url.trim()) return '请填写接口地址';
  if (!/^https?:\/\//i.test(draft.base_url.trim())) return '接口地址必须以 http:// 或 https:// 开头';
  if (!draft.provider.trim()) return '请填写供应商 / 协议';
  if (kind === 'embedding') {
    const dimension = Number(draft.dimension);
    if (!/^\d+$/.test(draft.dimension.trim()) || !Number.isInteger(dimension) || dimension < 1 || dimension > 65536) {
      return '向量维度必须是 1..65536 的整数';
    }
  }
  if (!draft.configured && draft.api_key === '******') return '当前模型未配置，请填写新的 API Key，或留空使用无需密钥的服务';
  return null;
}

export function buildModelPayload(kind: WeKnoraModelKind, draft: WeKnoraModelDraft, initial: WeKnoraModelEntry) {
  return {
    ...(initial.model_id ? { model_id: initial.model_id } : {}),
    name: draft.name.trim(),
    base_url: draft.base_url.trim(),
    provider: draft.provider.trim(),
    api_key: draft.api_key,
    ...(kind === 'embedding' ? { dimension: Number(draft.dimension) } : {}),
  };
}

export function needsReindexWarning(draft: WeKnoraModelDraft, initial: WeKnoraModelEntry): boolean {
  if (draft.kind !== 'embedding') return false;
  const base = draftFromEntry('embedding', initial);
  return draft.name.trim() !== base.name.trim() || draft.base_url.trim() !== base.base_url.trim() ||
    draft.provider.trim() !== base.provider.trim() || Number(draft.dimension) !== Number(base.dimension);
}

export function formatTestSummary(kind: WeKnoraModelKind, result: WeKnoraModelTestResult): string {
  if (!result.ok) return `连通性验证失败：${result.error || '上游未返回具体错误'}`;
  const dimension = kind === 'embedding' && result.dimension !== null ? `，实测维度 ${result.dimension}` : '';
  return `连通性验证通过（耗时 ${result.elapsed_ms} ms${dimension}）`;
}
