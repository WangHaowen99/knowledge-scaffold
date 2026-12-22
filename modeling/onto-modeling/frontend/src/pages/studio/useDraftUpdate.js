import { useEffect, useRef, useState } from 'react';
import { registerNavigationGuard } from '../../app/router.js';

export const DRAFT_CONFLICT_TEXT = '草稿已被其他窗口更新，本窗口修改无法暂存';
export const isDraftConflict = (error) => error?.code === 'draft_update_conflict';

// 标记只表示客户端最后确认的草稿，不记录历史或版本顺序。
export function useDraftUpdate() {
  const tag = useRef(null);
  const blocked = useRef(false);
  const [conflict, setConflict] = useState(false);
  const accept = (draft) => { tag.current = draft?.draft_update_tag ?? null; blocked.current = false; setConflict(false); };
  const reject = (error) => {
    if (!isDraftConflict(error)) return false;
    blocked.current = true;
    setConflict(true);
    return true;
  };
  useEffect(() => {
    if (!conflict) return undefined;
    const unload = (event) => { event.preventDefault(); event.returnValue = ''; };
    const unregister = registerNavigationGuard(() => !blocked.current || window.confirm('本窗口有尚未暂存的修改，离开将丢失这些修改。是否离开？'));
    window.addEventListener('beforeunload', unload);
    return () => { window.removeEventListener('beforeunload', unload); unregister(); };
  }, [conflict]);
  return { tag, blocked, conflict, accept, reject };
}
