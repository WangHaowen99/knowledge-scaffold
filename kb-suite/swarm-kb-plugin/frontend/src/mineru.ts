/** The deployment's MinerU setting as the knowledge-base page shows it (kb-gateway ``/v1/mineru``). */

export type MineruMode = 'pipeline' | 'hybrid' | 'vlm';
export type MineruSetting = { enabled: boolean; api_url: string; mode: MineruMode };
export type Status = { available: boolean; version?: string | null; message?: string | null };
export type Current = MineruSetting & { source: 'settings' | 'deployment'; status: Status };
export type BackendEntry = { id: string; label: string; healthy: boolean; supported: boolean; current?: Current; status?: Status; error?: string };
/** kb-gateway's mode check: one synthetic page parsed with the mode (supported null: it did not finish in time). */
export type ModeCheck = {
  mode: MineruMode;
  supported: boolean | null;
  slow: boolean;
  seconds: number | null;
  message: string | null;
  checked_at?: number;
};
export type Connectivity = { tested_at: number; backends: BackendEntry[] };
/** What kb-gateway keeps per MinerU address until the user runs the tests again. */
export type AddressRecord = { connectivity?: Connectivity; modes?: Partial<Record<MineruMode, ModeCheck>> };
export type Overview = { saved: MineruSetting | null; checks: Record<string, AddressRecord>; backends: BackendEntry[] };
export type ModeVerdict = { tone: 'ok' | 'warn' | 'bad' | 'pending'; badge: string; text: string };

export const MODES: { key: MineruMode; label: string; hint: string }[] = [
  { key: 'pipeline', label: 'Pipeline', hint: '版面与 OCR 小模型，CPU 可用，推荐' },
  { key: 'hybrid', label: 'Hybrid', hint: 'Pipeline 加视觉大模型，效果更好，需要 GPU / NPU' },
  { key: 'vlm', label: 'VLM', hint: '视觉大模型，需要 GPU / NPU' },
];

export const EMPTY: MineruSetting = { enabled: false, api_url: '', mode: 'pipeline' };

/** An address as kb-gateway keys it: no surrounding spaces, no trailing slash. */
export const normalUrl = (url: string) => url.trim().replace(/\/+$/, '');

/** The form's starting point: the saved setting; before anything is saved, MinerU is off. */
export function initialSetting(overview: Overview): MineruSetting {
  return overview.saved ?? EMPTY;
}

/** An address to offer before anything is saved: the one a backend runs with from its deployment. */
export function deploymentUrl(backends: BackendEntry[]): string {
  return backends.map((b) => b.current?.api_url ?? '').find((url) => url) ?? '';
}

/** One line per backend: reachable (with MinerU's version) or why not. */
export function statusLine(entry: BackendEntry, status: Status | undefined): { ok: boolean; text: string } {
  if (entry.error) return { ok: false, text: entry.error };
  if (!status) return { ok: false, text: '没有结果' };
  if (status.available) return { ok: true, text: `已连接${status.version ? `（MinerU ${status.version}）` : ''}` };
  return { ok: false, text: status.message || '连不上' };
}

/** "11-29 14:30" for a time kb-gateway recorded (seconds since the epoch). */
export function when(seconds: number | undefined): string {
  if (!seconds) return '';
  const d = new Date(seconds * 1000);
  const two = (n: number) => String(n).padStart(2, '0');
  return `${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`;
}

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
