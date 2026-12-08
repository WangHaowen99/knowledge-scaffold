import { useState } from 'react';
import MediaSettings from './MediaSettings';
import type { MediaKind } from './media';
import MineruSettings from './MineruSettings';
import { Tabs } from './ui';

type ParserTab = 'mineru' | MediaKind;

const TABS: { key: ParserTab; label: string }[] = [
  { key: 'mineru', label: 'MinerU' },
  { key: 'asr', label: '语音转写' },
  { key: 'video', label: '视频理解' },
];

/** The deployment's parsing services, one dialog: the switch at the top left picks MinerU, speech to text or video understanding. */
export default function ParserSettings({ onClose }: { onClose: () => void }) {
  const [tab, setTab] = useState<ParserTab>('mineru');
  const head = (
    <div className="parser-switch" aria-label="选择要配置的解析组件">
      <Tabs value={tab} items={TABS} onChange={setTab} variant="pill" />
    </div>
  );
  return tab === 'mineru' ? (
    <MineruSettings onClose={onClose} head={head} />
  ) : (
    <MediaSettings key={tab} kind={tab} onClose={onClose} head={head} />
  );
}
