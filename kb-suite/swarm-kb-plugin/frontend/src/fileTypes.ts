// Which files a backend takes: pure, so node tests load it directly.

const AUDIO = new Set(['mp3', 'wav', 'flac', 'aac', 'ogg', 'm4a', 'wma']);
const VIDEO = new Set(['mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv']);
const IMAGE = new Set(['png', 'jpg', 'jpeg', 'bmp', 'tif', 'tiff', 'gif', 'webp']);
const WHERE = '在知识库标题旁的设置按钮（「＋」左边）打开「解析组件」';

/**
 * Why a file of this name cannot go to a backend that declares `fileTypes`; null when it can (or nothing is declared).
 * `mediaSettings`: the backend takes audio and video once the deployment's speech-to-text or video-understanding
 * service is switched on (contract 9.10), so a refused recording says where to switch it on.
 */
export function unsupportedType(name: string, fileTypes: string[] | undefined, mediaSettings = false, mineruSettings = false): string | null {
  if (!fileTypes?.length) return null;
  const dot = name.lastIndexOf('.');
  const ext = dot > 0 ? name.slice(dot + 1).toLowerCase() : '';
  if (ext && fileTypes.includes(ext)) return null;
  if (mineruSettings && IMAGE.has(ext)) return `当前后端未接受 .${ext} 图片。${WHERE}，检查 MinerU 是否开启以及允许的图片格式`;
  if (mediaSettings && AUDIO.has(ext)) return `音频要先开启语音转写才能上传：${WHERE}，在「语音转写」里开启`;
  if (mediaSettings && VIDEO.has(ext)) return `视频要先开启语音转写或视频理解才能上传：${WHERE}，在「语音转写」或「视频理解」里开启`;
  const allowed = fileTypes.map((t) => t.toUpperCase()).join('、');
  return ext ? `不支持 .${ext} 文件，这个知识库支持 ${allowed}` : `文件没有扩展名，无法识别类型；这个知识库支持 ${allowed}`;
}
