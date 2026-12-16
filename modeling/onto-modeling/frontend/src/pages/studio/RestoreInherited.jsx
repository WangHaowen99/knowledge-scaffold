import { useState } from 'react';
import { errorText } from '../../api/errors.js';
import { Button, Modal } from '../../ui/index.jsx';
import { inheritanceEditing } from './inheritanceEditing.js';

export default function RestoreInherited({ api, pid, entry, member, disabled, onRestored }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const protection = entry.base_protection;
  const readonly = inheritanceEditing(entry).wholeEntryReadonly;
  const definition = protection?.restore_members?.find((item) => item.id === member);
  if (!definition || protection.readonly) return null;
  const restore = async () => {
    if (disabled || readonly || busy) return;
    setBusy(true);
    try {
      await api.restoreDependencyMember(pid, protection.dependency, {
        path: entry.path, member, expected_head: entry.head,
      });
      setOpen(false);
      await onRestored();
    } catch (error) { setMessage(errorText(error)); }
    finally { setBusy(false); }
  };
  return <>
    <Button size="xs" kind="ghost" disabled={disabled || readonly || busy} onClick={() => { setMessage(''); setOpen(true); }}>恢复上游定义</Button>
    <Modal open={open} onClose={() => !busy && setOpen(false)} title={`恢复「${definition.label}」的上游定义？`}
      foot={<><Button disabled={busy} onClick={() => setOpen(false)}>保留当前定制</Button>
        <Button kind="primary" disabled={disabled || readonly || busy} onClick={restore}>恢复定义</Button></>}>
      <p>将此成员恢复为当前采用的公共版本定义，并清除它的本地覆盖记录。</p>
      <p className="sm muted">其他场景内容保持不变。此操作会保存一次迭代，可通过版本历史回退。</p>
      {message ? <p role="alert">{message}</p> : null}
    </Modal>
  </>;
}
