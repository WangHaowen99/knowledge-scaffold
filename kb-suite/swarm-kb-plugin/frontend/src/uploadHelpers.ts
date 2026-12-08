// Texts and numbers of the upload menu, tray and options dialog.

const CATEGORIES: [string, string[]][] = [
  ['PDF', ['pdf']],
  ['Word', ['doc', 'docx']],
  ['PPT', ['ppt', 'pptx']],
  ['Excel', ['xls', 'xlsx']],
  ['CSV', ['csv', 'tsv']],
  ['Markdown', ['md', 'markdown']],
  ['TXT', ['txt', 'text']],
  ['HTML', ['html', 'htm', 'mhtml']],
  ['图片', ['png', 'jpg', 'jpeg', 'bmp', 'tif', 'tiff', 'gif', 'webp']],
  ['音频', ['mp3', 'wav', 'flac', 'aac', 'ogg', 'm4a', 'wma']],
  ['视频', ['mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv']],
];

/** What can be uploaded, by category: only categories the backend declares, 等 when it takes more than those. */
export function fileTypeSummary(fileTypes: string[] | undefined, maxMb: number): string {
  const limit = `单个不超过 ${maxMb}MB`;
  if (!fileTypes?.length) return `支持 PDF、Word、PPT、Excel、CSV、Markdown、TXT、HTML，${limit}`;
  const types = new Set(fileTypes.map((t) => t.toLowerCase().replace(/^\./, '')));
  const named = CATEGORIES.filter(([, exts]) => exts.some((e) => types.has(e)));
  const covered = new Set(named.flatMap(([, exts]) => exts));
  const rest = [...types].filter((t) => !covered.has(t));
  if (!named.length) return `支持 ${rest.map((t) => t.toUpperCase()).join('、')}，${limit}`;
  return `支持 ${named.map(([label]) => label).join('、')}${rest.length ? ' 等' : ''}，${limit}`;
}

/** Where the upload menu sends files: the folder path inside the knowledge base, or the knowledge base itself at its top level. */
export function uploadTargetLabel(kbName: string, folder: string): string {
  return folder ? folder.split('/').filter(Boolean).join(' / ') : kbName;
}

/** The type tag of a file being uploaded: its extension, as the file list shows it. */
export function uploadTypeTag(name: string): string {
  const base = name.slice(name.lastIndexOf('/') + 1);
  const dot = base.lastIndexOf('.');
  const ext = dot > 0 ? base.slice(dot + 1) : '';
  return (ext || 'file').toUpperCase().slice(0, 4);
}

/** One −/+ step of a number field, kept within its bounds; an empty field steps from the lower bound. */
export function stepNumber(value: number, delta: number, min?: number, max?: number): number {
  const from = Number.isFinite(value) ? value : min ?? 0;
  let next = from + delta;
  if (min !== undefined) next = Math.max(min, next);
  if (max !== undefined) next = Math.min(max, next);
  return next;
}
