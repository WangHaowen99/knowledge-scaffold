import { rpc, RpcError } from './rpc';
import type { DocumentItem } from './types';
import { checkUpload, UploadCancelled } from './uploadQueue';

// the page's own cap; a backend behind kb-gateway may advertise its own (limits.max_upload_mb)
export const MAX_FILE_MB = 200;

export const ACCEPT =
  '.pdf,.docx,.doc,.pptx,.ppt,.xlsx,.xls,.csv,.tsv,.md,.markdown,.txt,.json,.html,.htm,.epub';

function toBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return window.btoa(binary);
}

async function sha256Hex(file: Blob): Promise<string | undefined> {
  if (!window.isSecureContext || !window.crypto?.subtle) return undefined;
  const digest = await window.crypto.subtle.digest('SHA-256', await file.arrayBuffer());
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');
}


type UploadSession = {
  upload_id: string;
  part_size: number;
  part_count: number;
  received?: Record<string, string>;
  accepted?: boolean;
};

const activeUploads = new Set<string>();

function resumeSession(key: string) {
  const fresh = Array.from(window.crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
  let token = fresh;
  try {
    const previous = sessionStorage.getItem(key);
    if (previous && /^[a-f0-9]{32}$/.test(previous) && !activeUploads.has(previous)) token = previous;
    if (!previous || !activeUploads.has(previous)) sessionStorage.setItem(key, token);
  } catch {}
  activeUploads.add(token);
  return {
    token,
    release(clear: boolean) {
      activeUploads.delete(token);
      try {
        if (clear && sessionStorage.getItem(key) === token) sessionStorage.removeItem(key);
      } catch {}
    },
  };
}

function transient(error: unknown): error is RpcError {
  return error instanceof RpcError && (['disconnected', 'timeout'].includes(error.code) ||
    [408, 429].includes(error.status) || error.status >= 500);
}

export class UploadResultUnknown extends Error {}

export async function uploadFile(
  kbId: string,
  file: File,
  onProgress: (ratio: number) => void,
  maxMb = MAX_FILE_MB,
  folderPath?: string,
  signal?: AbortSignal,
  uploadBatchId?: string,
  resumable = false,
): Promise<DocumentItem> {
  checkUpload(signal);
  if (file.size > maxMb * 1024 * 1024) throw new Error(`文件超过 ${maxMb}MB`);
  if (file.size === 0) throw new Error('文件为空');
  const sha256 = resumable ? undefined : await sha256Hex(file);
  checkUpload(signal);
  const session = resumable ? resumeSession('ojw.upload:' + JSON.stringify([kbId, folderPath, file.name, file.size, file.lastModified])) : null;
  let clear = false;
  let completing = false;
  try {
    for (let attempt = 0; ; attempt++) {
      checkUpload(signal);
      try {
        const begin = await rpc.call<UploadSession>('upload.begin', {
          kb_id: kbId, file_name: file.name, folder_path: folderPath, file_size: file.size,
          sha256, upload_batch_id: uploadBatchId,
          ...(session && { process_overrides: { resume_id: session.token } }),
        });
        if (!begin.upload_id || !(begin.part_size > 0) || Math.ceil(file.size / begin.part_size) !== begin.part_count) {
          throw new Error('上传服务返回的分片信息无效');
        }
        for (let index = 0; !begin.accepted && index < begin.part_count; index++) {
          checkUpload(signal);
          const start = index * begin.part_size;
          const part = file.slice(start, start + begin.part_size);
          const hash = begin.received?.[index];
          if (!hash || hash !== await sha256Hex(part)) {
            const data = toBase64(await part.arrayBuffer());
            checkUpload(signal);
            await rpc.call('upload.part', { upload_id: begin.upload_id, index, data }, 300000);
          }
          checkUpload(signal);
          onProgress((index + 1) / begin.part_count);
        }
        checkUpload(signal);
        completing = true;
        const doc = await rpc.call<DocumentItem>('upload.complete', { upload_id: begin.upload_id }, 62 * 60_000);
        clear = true;
        checkUpload(signal);
        return doc;
      } catch (err) {
        if (err instanceof RpcError && err.code === 'upload_cancelled') {
          clear = true;
          throw new UploadCancelled();
        }
        if (err instanceof RpcError && err.code === 'upload_changed') clear = true;
        if (session && attempt < 3 && (transient(err) || (err instanceof RpcError &&
            (err.status === 404 || ['upload_session_expired', 'ingest_in_progress'].includes(err.code))))) {
          await new Promise((resolve) => window.setTimeout(resolve, 600 * 2 ** attempt));
          continue;
        }
        if (transient(err) && completing) throw new UploadResultUnknown('结果待核对，请刷新文档列表后确认');
        if (session && transient(err)) throw new Error('上传中断，请在当前页面重新选择原文件续传');
        throw err;
      }
    }
  } finally {
    session?.release(clear || !!signal?.aborted);
  }
}
