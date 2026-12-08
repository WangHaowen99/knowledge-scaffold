/** The deployment's speech-to-text and video-understanding settings as the knowledge-base page shows them (kb-gateway ``/v1/media/{kind}``). */

export type MediaKind = 'asr' | 'video';
export type MediaSetting = { enabled: boolean; api_url: string; model: string; api_key: string };
export type MediaStatus = { available: boolean; message?: string | null };
export type MediaCurrent = MediaSetting & { source: 'settings' | 'deployment'; status: MediaStatus };
export type MediaBackend = { id: string; label: string; healthy: boolean; supported: boolean; current?: MediaCurrent; status?: MediaStatus; error?: string };
export type MediaOverview = { kind: MediaKind; saved: MediaSetting | null; backends: MediaBackend[] };
export type MediaTest = { api_url: string; tested_at: number; backends: MediaBackend[] };

/** What kb-gateway shows instead of a kept key; sent back, it keeps the key. */
export const MASK = '******';

export const MEDIA_KINDS: Record<MediaKind, { label: string; switchLabel: string; hint: string; modelPlaceholder: string }> = {
  asr: {
    label: '语音转写',
    switchLabel: '用语音转写解析音频和视频的声音',
    hint: '音频文件和视频音轨交给它转成文字。填 OpenAI 兼容的转写服务（如 Whisper 的 /audio/transcriptions）；模型名含 qwen-audio 时按 Qwen-Audio 调用',
    modelPlaceholder: 'whisper-1',
  },
  video: {
    label: '视频理解',
    switchLabel: '用视觉模型描述视频画面',
    hint: '视频每 30 秒抽一帧，最多 20 帧交给它描述，相近的画面合成一个场景。不开时视频只有语音转写的内容',
    modelPlaceholder: 'qwen-vl-plus',
  },
};

export const EMPTY_MEDIA: MediaSetting = { enabled: false, api_url: '', model: '', api_key: '' };

/** The form's starting point: the saved setting; before anything is saved, the service is off. */
export function initialMedia(overview: MediaOverview): MediaSetting {
  return overview.saved ?? EMPTY_MEDIA;
}

/** Saving an enabled setting needs a model. */
export function mediaSaveBlock(form: MediaSetting): string | null {
  return form.enabled && !form.model.trim() ? '开启后要填写模型名' : null;
}

/**
 * The toast after 测试: every backend that takes the setting made the call, or the first one that did not and why.
 * Backends that do not use the setting are left out.
 */
export function testToast(result: { backends: MediaBackend[] }): { ok: boolean; text: string } {
  const used = result.backends.filter((b) => b.supported);
  if (!used.length) return { ok: false, text: '没有知识后端使用这项设置' };
  const failed = used.find((b) => b.error || !b.status?.available);
  if (failed) return { ok: false, text: `测试未通过：${failed.label}，${failed.error ?? failed.status?.message ?? '没有结果'}` };
  const how = used[0].status?.message;
  return { ok: true, text: `测试通过：${used.map((b) => b.label).join('、')}${how ? `，${how}` : ''}` };
}

/** What an empty address means. */
export function addressNote(url: string): string {
  return url.trim() ? '' : '留空：沿用这个后端部署的主模型服务（地址和密钥）';
}

/** One line per backend: reachable, switched off, or why not. */
export function mediaStatusLine(entry: MediaBackend, status: MediaStatus | undefined): { tone: 'ok' | 'off' | 'bad'; text: string } {
  if (entry.error) return { tone: 'bad', text: entry.error };
  if (!status) return { tone: 'bad', text: '没有结果' };
  if (status.available) return { tone: 'ok', text: status.message ? `已连通（${status.message}）` : '已连通' };
  return { tone: 'bad', text: status.message || '连不上' };
}

/**
 * A backend's row: what it reaches at the address in the form once that was tested, else the service it uses
 * now (or that it is off). ``detail`` (where the setting comes from, the address in use) goes in the tooltip.
 */
export function mediaBackendRow(entry: MediaBackend, tested: MediaBackend | undefined): { tone: 'ok' | 'off' | 'bad'; text: string; detail: string } {
  const using = entry.current;
  const source = using ? (using.source === 'settings' ? '页面设置' : '部署配置') : '';
  if (!tested && using && !using.enabled && !entry.error) return { tone: 'off', text: '未开启', detail: source ? `现在使用${source}` : '' };
  const line = tested ? mediaStatusLine(tested, tested.status) : mediaStatusLine(entry, using?.status);
  const model = !tested && using?.model ? `模型 ${using.model}` : '';
  const detail = [tested ? '测试结果' : source ? `现在使用${source}` : '', model].filter(Boolean).join('：');
  return { ...line, detail };
}
