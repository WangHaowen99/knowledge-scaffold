import { Button, Icon } from '../../ui/index.jsx';
import { toast } from '../../app/toast.jsx';
import { copyText } from './parts.jsx';
import { DRAFT_CONFLICT_TEXT } from './useDraftUpdate.js';

export default function DraftConflictNote({ content, onReload }) {
  return <div className="note amber mb12" role="alert">
    <Icon name="alert" />
    <div className="grow">{DRAFT_CONFLICT_TEXT}</div>
    <Button size="xs" onClick={async () => toast(await copyText(content) ? '已复制本窗口内容' : '复制失败，请手动选择', 'copy')}>复制本窗口内容</Button>
    <Button size="xs" onClick={() => {
      if (window.confirm('将丢弃本窗口未暂存的修改，是否重新加载草稿？')) onReload();
    }}>重新加载草稿</Button>
  </div>;
}
