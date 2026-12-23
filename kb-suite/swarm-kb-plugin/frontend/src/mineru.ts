/** The deployment's MinerU setting as the knowledge-base page shows it (kb-gateway ``/v1/mineru``). */

export type MineruMode = 'pipeline' | 'hybrid' | 'vlm';
export type MineruSetting = { enabled: boolean; api_url: string; mode: MineruMode };
export type Status = { available: boolean; version?: string | null; message?: string | null };
export type Current = MineruSetting & { source: 'settings' | 'deployment'; status: Status };
export type BackendEntry = { id: string; label: string; healthy: boolean; supported: boolean; personal?: boolean; enabled?: boolean; current?: Current; status?: Status; error?: string };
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
export type BackendTone = 'ok' | 'off' | 'bad';

export const MODES: { key: MineruMode; label: string; hint: string }[] = [
  { key: 'pipeline', label: 'Pipeline', hint: '版面与 OCR 小模型，CPU 可用，推荐' },
  { key: 'hybrid', label: 'Hybrid', hint: 'Pipeline 加视觉大模型，效果更好，需要 GPU / NPU' },
  { key: 'vlm', label: 'VLM', hint: '视觉大模型，需要 GPU / NPU' },
];

export const DEFAULT_URL = 'http://host.docker.internal:18001';
export const EMPTY: MineruSetting = { enabled: false, api_url: DEFAULT_URL, mode: 'pipeline' };

/** An address as kb-gateway keys it: no surrounding spaces, no trailing slash. */
export const normalUrl = (url: string) => url.trim().replace(/\/+$/, '');

/** The form's starting point: the saved setting; before anything is saved, MinerU is off with the default local address. */
export function initialSetting(overview: Overview): MineruSetting {
  return overview.saved ?? EMPTY;
}

/** When every supported backend fails to reach MinerU, all modes on that address are unavailable. */
export function unreachableModes(backends: BackendEntry[], testedAt: number): Partial<Record<MineruMode, ModeCheck>> | null {
  const used = backends.filter((b) => b.supported);
  if (!used.length || used.some((b) => !b.error && b.status?.available)) return null;
  const message = used.map((b) => b.error ?? b.status?.message).find(Boolean) ?? '连不上 MinerU';
  const out: Partial<Record<MineruMode, ModeCheck>> = {};
  for (const { key } of MODES) {
    out[key] = { mode: key, supported: false, slow: false, seconds: null, message, checked_at: testedAt };
  }
  return out;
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

/** The toast after 测试: every backend that uses MinerU reached it (with its version), or the first that did not and why. */
export function connectivityToast(backends: BackendEntry[]): { ok: boolean; text: string } {
  const used = backends.filter((b) => b.supported);
  if (!used.length) return { ok: false, text: '没有知识后端使用 MinerU 设置' };
  const failed = used.find((b) => b.error || !b.status?.available);
  if (failed) return { ok: false, text: `连接失败：${failed.label}，${failed.error ?? failed.status?.message ?? '没有结果'}` };
  const version = used.find((b) => b.status?.version)?.status?.version;
  return { ok: true, text: `连接成功：${used.map((b) => b.label).join('、')}${version ? `（MinerU ${version}）` : ''}` };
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

/** A mode card's short verdict: 「可用 · 3.2 秒/页」, 「很慢 · 95 秒/页」, 「不可用」 or 「校验中…」. */
export function cardVerdict(check: ModeCheck | 'running' | undefined): { tone: ModeVerdict['tone']; text: string } | null {
  const verdict = modeVerdict(check);
  if (!verdict) return null;
  const seconds = check && check !== 'running' && check.seconds !== null && check.supported !== false ? ` · ${check.seconds} 秒/页` : '';
  return { tone: verdict.tone, text: `${verdict.badge}${seconds}` };
}

/**
 * A backend's row: what it reaches at the address in the form once that address was tested, else the
 * MinerU it uses now. ``tone`` maps to green (ok), grey (off: disabled / unsupported / checking), or red (bad).
 */
export function backendRow(
  entry: BackendEntry,
  tested: BackendEntry | undefined,
  url: string,
  pending = false,
): { ok: boolean; tone: BackendTone; text: string; detail: string } {
  const using = entry.current;
  const source = using ? (using.source === 'settings' ? '页面设置' : '部署配置') : '';
  const address = using?.api_url && normalUrl(using.api_url) !== url ? using.api_url : '';
  if (tested) {
    if (!tested.supported) return { ok: false, tone: 'off', text: tested.error || '不使用 MinerU 设置', detail: '测试结果' };
    const line = statusLine(tested, tested.status);
    const text = line.ok ? line.text.replace(/^已连接（MinerU (.+)）$/, '已连通 · MinerU $1').replace(/^已连接$/, '已连通') : line.text;
    const detail = ['测试结果', address].filter(Boolean).join('：');
    return { ok: line.ok, tone: line.ok ? 'ok' : 'bad', text, detail };
  }
  if (!entry.supported) {
    return { ok: false, tone: 'off', text: entry.error || '不使用 MinerU 设置', detail: '' };
  }
  if (entry.personal) return { ok: Boolean(entry.enabled), tone: entry.enabled ? 'ok' : 'off', text: entry.enabled ? '已开启' : '未开启', detail: '个人配置' };
  if (pending && !using && !entry.error) {
    if (!entry.healthy) return { ok: false, tone: 'bad', text: '当前不可用', detail: '' };
    return { ok: false, tone: 'off', text: '检测连通性中…', detail: '' };
  }
  if (using && !using.enabled && !entry.error) {
    return { ok: false, tone: 'off', text: '未开启', detail: source ? `现在使用${source}` : '' };
  }
  const line = statusLine(entry, using?.status);
  const text = line.ok ? line.text.replace(/^已连接（MinerU (.+)）$/, '已连通 · MinerU $1').replace(/^已连接$/, '已连通') : line.text;
  const detail = [source ? `现在使用${source}` : '', address].filter(Boolean).join('：');
  return { ok: line.ok, tone: line.ok ? 'ok' : 'bad', text, detail };
}
