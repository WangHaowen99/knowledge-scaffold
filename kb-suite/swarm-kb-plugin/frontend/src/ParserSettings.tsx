import { useState } from 'react';
import MediaSettings from './MediaSettings';
import type { MediaKind } from './media';
import MineruSettings from './MineruSettings';
import { Modal, Tabs } from './ui';
import { useBackends } from './backend';
import BackendSettings from './BackendSettings';

type ParserTab = 'mineru' | 'options' | MediaKind;

const TABS: { key: ParserTab; label: string }[] = [
  { key: 'mineru', label: 'MinerU' },
  { key: 'asr', label: '语音转写' },
  { key: 'video', label: '视频理解' },
];

/** The deployment's parsing services, one dialog: the switch at the top left picks MinerU, speech to text or video understanding. */
export default function ParserSettings({ onClose }: { onClose: () => void }) {
  const [tab, setTab] = useState<ParserTab>('mineru');
  const backend = useBackends()?.find((item) => item.id === 'dap');
  const items = backend ? [...TABS, { key: 'options' as const, label: '解析偏好' }] : TABS;
  const head = (
    <div className="parser-switch" aria-label="选择要配置的解析组件">
      <Tabs value={tab} items={items} onChange={setTab} variant="pill" />
    </div>
  );
  if (tab === 'options') return (
    <Modal title="个人解析偏好" head={head} width={640} className="mineru-modal" onClose={onClose}>
      <p className="field-hint">仅用于本人后续上传的文件，须先启用对应的解析组件。</p>
      {backend && <BackendSettings backend={backend} schema={{ type: 'object', properties: {
        parse_pdf: { type: 'boolean', title: '使用 MinerU 解析 PDF', default: true },
        parse_images: { type: 'boolean', title: '使用 MinerU 解析图片', default: true },
        video_audio: { type: 'boolean', title: '转写视频中的音轨', default: true },
      } }} />}
    </Modal>
  );
  return tab === 'mineru' ? (
    <MineruSettings onClose={onClose} head={head} />
  ) : (
    <MediaSettings key={tab} kind={tab} onClose={onClose} head={head} />
  );
}
