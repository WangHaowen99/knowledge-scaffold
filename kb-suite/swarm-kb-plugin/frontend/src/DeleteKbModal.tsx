// Deleting a knowledge base: says what goes with it and asks for its name before the button works.
import { Trash2 } from 'lucide-react';
import { useState } from 'react';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { KnowledgeBase } from './types';
import { Button, Field, Modal, Spinner } from './ui';

/** The settings page's danger block: what deleting takes away, and the button that opens the confirmation. */
export function DeleteKbSection({ kb, onDeleted }: { kb: KnowledgeBase; onDeleted: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="danger-zone kb-danger">
      <h3 className="section-title">删除知识库</h3>
      <p className="kb-danger-text">
        删除「{kb.name}」及其中 {kb.stats.documents} 个文档，删除后不可恢复。
      </p>
      <Button variant="danger" icon={<Trash2 size={14} />} onClick={() => setOpen(true)}>
        删除知识库
      </Button>
      {open ? <DeleteKbModal kb={kb} onClose={() => setOpen(false)} onDeleted={onDeleted} /> : null}
    </div>
  );
}

export default function DeleteKbModal({ kb, onClose, onDeleted }: { kb: KnowledgeBase; onClose: () => void; onDeleted: () => void }) {
  const notify = useToast();
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const matches = typed.trim() === kb.name;
  const s = kb.stats;
  const goes = [
    `${s.documents} 个文档和原文件`,
    ...(s.chunks !== undefined ? [`${s.chunks.toLocaleString()} 个分块，以及向量和关键词索引`] : ['全部索引']),
    ...(s.wiki_pages ? [`${s.wiki_pages} 个 Wiki 页面`] : []),
  ];
  const remove = async () => {
    if (!matches) return;
    setBusy(true);
    try {
      await rpc.call('kbs.delete', { kb_id: kb.id });
      notify('知识库已删除');
      onDeleted();
    } catch (err) {
      notify(errorText(err), true);
      setBusy(false);
    }
  };
  return (
    <Modal
      title={`删除知识库「${kb.name}」`}
      width={480}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button variant="danger-solid" disabled={!matches || busy} onClick={remove}>
            {busy ? <Spinner /> : null}删除知识库
          </Button>
        </>
      }
    >
      <p className="delete-lead">下面这些会一起删除，不能恢复：</p>
      <ul className="delete-list">
        {goes.map((g) => (
          <li key={g}>{g}</li>
        ))}
      </ul>
      <p className="delete-lead">删除后，Swarm 的 agent 和 DA 都检索不到这个知识库。</p>
      <Field label={`输入知识库名称「${kb.name}」确认`}>
        <input
          className="input"
          autoFocus
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && void remove()}
        />
      </Field>
    </Modal>
  );
}
