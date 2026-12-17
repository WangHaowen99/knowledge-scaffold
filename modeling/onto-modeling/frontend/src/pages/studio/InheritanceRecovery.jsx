import { useState } from 'react';
import { useApp, useProject } from '../../app/context.js';
import { hrefFor, navigate, pagePath } from '../../app/router.js';
import { toast } from '../../app/toast.jsx';
import { errorText } from '../../api/errors.js';
import { Button, Modal } from '../../ui/index.jsx';

export default function InheritanceRecovery({ entry }) {
  const { api } = useApp();
  const { pid, extensions } = useProject();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const protection = entry.base_protection;
  if (protection?.parse_valid !== false) return null;
  const page = extensions?.pages?.find((item) => item.pack === protection.pack && item.ui);
  const upstreamInvalid = protection.base_parse_valid !== true;
  const errors = protection.parse_errors || [];
  const reviewCurrent = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const status = await api.dependencyStatus(pid);
      await api.pluginDependencyCall(pid, protection.pack, 'deps.begin', {
        release_id: status.deps[protection.dependency].release_id,
      });
      setConfirm(false);
      navigate(pagePath(page.id, pid));
    } catch (error) { toast(errorText(error), 'alert'); }
    finally { setBusy(false); }
  };
  return (
    <div className="note amber mb12">
      <div className="grow">
        <b>处理继承成员歧义</b>
        <p className="sm mt8">{upstreamInvalid
          ? '采用的上游定义无法唯一解析。请先在上游修正重复属性或关系并发布新版本，再在当前项目处理公共版本更新。'
          : '当前对象无法唯一解析。请在公共版本更新预览中核对；定制模式可人工编辑合并候选，检查通过后恢复正常编辑。'}</p>
        <p className="xs muted mt8">已有草稿请先查看并复制保留所需内容，再主动放弃，否则无法开始版本更新。采用整份上游定义会替换该对象的本地扩展，请先核对。</p>
        {errors.length ? <ul className="sm mt8" style={{ paddingLeft: 18 }}>
          {errors.map((error, index) => <li key={index}>{error.source === 'base' ? '上游底座' : '当前对象'}第 {error.line} 行：{error.message}</li>)}
        </ul> : null}
        {protection.parse_error_count > errors.length ? <p className="xs muted">另有 {protection.parse_error_count - errors.length} 处，请查看原文核对。</p> : null}
        <div className="row g8 mt8">
          {protection.source_project_id ? <a className="link" href={hrefFor(pagePath('studio-table', protection.source_project_id), { entry: entry.id })}>打开上游对象</a> : null}
          {page ? <a className="link" href={hrefFor(pagePath(page.id, pid))}>处理公共版本更新</a> : null}
          {!upstreamInvalid && page ? <Button size="xs" disabled={!!entry.write_pause || busy}
            onClick={() => setConfirm(true)}>按当前版本修复</Button> : null}
        </div>
        <Modal open={confirm} onClose={() => !busy && setConfirm(false)} title="按当前采用版本核对并修复？"
          foot={<><Button disabled={busy} onClick={() => setConfirm(false)}>暂不处理</Button>
            <Button kind="primary" disabled={busy} onClick={reviewCurrent}>开始核对</Button></>}>
          <p>将通过现有公共版本更新流程核对当前对象。期间暂停其他编辑、构建和发布；完成检查前正式内容不变。</p>
          <p className="sm muted">定制模式可人工去重并保留本地扩展；采用整份上游定义会替换本地扩展，请先核对。已有草稿须先主动处理。</p>
        </Modal>
      </div>
    </div>
  );
}
