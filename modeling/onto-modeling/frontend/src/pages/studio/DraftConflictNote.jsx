import { Button, Icon } from '../../ui/index.jsx';
import { DRAFT_CONFLICT_TEXT } from './useDraftUpdate.js';

export default function DraftConflictNote({ onReload }) {
  return <div className="note amber mb12" role="alert">
    <Icon name="alert" />
    <div className="grow">{DRAFT_CONFLICT_TEXT}</div>
    <Button size="xs" onClick={() => {
      if (window.confirm('将丢弃本窗口未暂存的修改，是否重新加载草稿？')) onReload();
    }}>重新加载草稿</Button>
  </div>;
}
