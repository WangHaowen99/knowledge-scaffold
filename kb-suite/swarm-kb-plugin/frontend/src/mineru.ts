/** The deployment's MinerU setting as the knowledge-base page shows it (kb-gateway ``/v1/mineru``). */

export type MineruMode = 'pipeline' | 'hybrid' | 'vlm';
export type MineruSetting = { enabled: boolean; api_url: string; mode: MineruMode };
export type Status = { available: boolean; version?: string | null; message?: string | null };
export type Current = MineruSetting & { source: 'settings' | 'deployment'; status: Status };
export type BackendEntry = { id: string; label: string; healthy: boolean; supported: boolean; current?: Current; status?: Status; error?: string };
export type Overview = { saved: MineruSetting | null; backends: BackendEntry[] };

export const MODES: { key: MineruMode; label: string; hint: string }[] = [
  { key: 'pipeline', label: 'Pipeline', hint: '版面与 OCR 小模型，CPU 可用，推荐' },
  { key: 'hybrid', label: 'Hybrid', hint: 'Pipeline 加视觉大模型，效果更好，需要 GPU / NPU' },
  { key: 'vlm', label: 'VLM', hint: '视觉大模型，需要 GPU / NPU' },
];

export const EMPTY: MineruSetting = { enabled: false, api_url: '', mode: 'pipeline' };

/** The form's starting point: the saved setting, else what a backend runs with from its deployment. */
export function initialSetting(overview: Overview): MineruSetting {
  if (overview.saved) return overview.saved;
  const currents = overview.backends.map((b) => b.current).filter((c): c is Current => Boolean(c));
  const chosen = currents.find((c) => c.enabled) ?? currents[0];
  return chosen ? { enabled: chosen.enabled, api_url: chosen.api_url, mode: chosen.mode } : EMPTY;
}

/** One line per backend: reachable (with MinerU's version) or why not. */
export function statusLine(entry: BackendEntry, status: Status | undefined): { ok: boolean; text: string } {
  if (entry.error) return { ok: false, text: entry.error };
  if (!status) return { ok: false, text: '没有结果' };
  if (status.available) return { ok: true, text: `已连接${status.version ? `（MinerU ${status.version}）` : ''}` };
  return { ok: false, text: status.message || '连不上' };
}

/** kb-gateway's mode check: one synthetic page parsed with the mode (supported null: it did not finish in time). */
export type ModeCheck = { mode: MineruMode; supported: boolean | null; slow: boolean; seconds: number | null; message: string | null };
export type ModeVerdict = { tone: 'ok' | 'warn' | 'bad' | 'pending'; badge: string; text: string };

export const checkKey = (url: string, mode: MineruMode) => `${url.trim().replace(/\/+$/, '')}|${mode}`;

/** What a mode card says about a check: running, usable, usable but slow, or not usable (and why). */
export function modeVerdict(check: ModeCheck | 'running' | undefined): ModeVerdict | null {
  if (check === undefined) return null;
  if (check === 'running') return { tone: 'pending', badge: '校验中…', text: '正在用一页合成文档试解析，最多约 90 秒' };
  if (check.supported === false) return { tone: 'bad', badge: '不可用', text: check.message || '这台 MinerU 不支持这个模式' };
  if (check.supported === null || check.slow) return { tone: 'warn', badge: '很慢', text: check.message || '这个模式在这台 MinerU 上很慢' };
  const took = check.seconds === null ? '' : `，试解析 1 页用了 ${check.seconds} 秒`;
  return { tone: 'ok', badge: '可用', text: `这台 MinerU 支持这个模式${took}` };
}

/** Saving waits for the chosen mode's check and is refused for a mode found unusable. */
export function saveBlock(enabled: boolean, check: ModeCheck | 'running' | undefined): string | null {
  if (!enabled) return null;
  if (check === 'running') return '正在校验解析模式';
  if (check?.supported === false) return '这台 MinerU 不支持所选的解析模式';
  return null;
}
