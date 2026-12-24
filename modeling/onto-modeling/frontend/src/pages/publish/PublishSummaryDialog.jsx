// 发布知识包时的「变更摘要（选填）」弹框：支持手填摘要、AI 生成、跳过摘要（由后台生成规则摘要）。
import { useEffect, useState } from 'react';
import { Button, Modal, cx } from '../../ui/index.jsx';

export const SUMMARY_MAX_CHARS = 1000;

export function buildSummaryPayload(mode, text) {
  if (mode === 'ai') return { summary_mode: 'ai' };
  const trimmed = String(text || '').trim();
  if (mode === 'manual') {
    if (!trimmed || Array.from(trimmed).length > SUMMARY_MAX_CHARS) return null;
    return { summary_mode: 'manual', summary_text: trimmed };
  }
  return { summary_mode: 'rule' };
}

export default function PublishSummaryDialog({
  open, versionLabel = '', busy = false, onClose, onConfirm,
}) {
  const [mode, setMode] = useState('manual');
  const [text, setText] = useState('');

  useEffect(() => {
    if (!open) return;
    setMode('manual');
    setText('');
  }, [open]);

  const trimmed = text.trim();
  // 与后端按 Unicode 字符计数保持一致，不截断输入或拆开代理对。
  const summaryLength = Array.from(trimmed).length;
  const tooLong = summaryLength > SUMMARY_MAX_CHARS;
  const canConfirm = mode === 'ai' || (mode === 'manual' && summaryLength > 0 && !tooLong);
  const submit = (overrideMode) => {
    if (busy) return;
    const finalMode = overrideMode || mode;
    const payload = buildSummaryPayload(finalMode, text);
    if (payload) onConfirm?.(payload);
  };

  return (
    <Modal
      open={open}
      onClose={busy ? undefined : onClose}
      icon="upload"
      w={540}
      title="发布知识包"
      sub={versionLabel ? `源版本 ${versionLabel}` : '确认发布并记录本次变更摘要'}
      foot={(
        <>
          <Button kind="ghost" disabled={busy} onClick={() => submit('rule')}>跳过摘要</Button>
          <span className="sp" />
          <Button disabled={busy} onClick={onClose}>取消</Button>
          <Button kind="primary" icon="upload" disabled={busy || !canConfirm} onClick={() => submit()}>
            {busy ? '发布中…' : '发布版本'}
          </Button>
        </>
      )}
    >
      <div className="pb-sum-head">
        <span className="b">变更摘要（选填）</span>
        <div className="pb-sum-modes" role="radiogroup" aria-label="变更摘要方式">
          <button
            type="button"
            className={cx('pb-sum-tab', mode === 'manual' && 'on')}
            disabled={busy}
            onClick={() => setMode('manual')}
          >
            手填摘要
          </button>
          <button
            type="button"
            className={cx('pb-sum-tab', mode === 'ai' && 'on')}
            disabled={busy}
            onClick={() => setMode('ai')}
          >
            AI 生成
          </button>
        </div>
      </div>

      {mode === 'manual' ? (
        <div className="pb-sum-body">
          <textarea
            className="pb-sum-input"
            rows={5}
            aria-invalid={tooLong}
            aria-describedby={tooLong ? 'publish-summary-error' : undefined}
            disabled={busy}
            placeholder="输入本次变更摘要…（确认发布时随版本保存，可立即查询）"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          {tooLong && (
            <div id="publish-summary-error" role="alert" className="xs">
              变更摘要最多 {SUMMARY_MAX_CHARS} 个字符，当前 {summaryLength} 个，请缩短后再发布。
            </div>
          )}
          <div className="pb-sum-foot xs muted">
            <span>手填内容会随正式版本立即保存并展示在变更总览中；若不填写可直接点击左下角「跳过摘要」。</span>
            <span className="num">{summaryLength} / {SUMMARY_MAX_CHARS}</span>
          </div>
        </div>
      ) : (
        <div className="pb-sum-ai">
          <div className="b">对比本次与上一正式版，在后台由 AI 提炼变更摘要</div>
          <ul className="pb-sum-ai-list xs muted">
            <li>确认后先返回正式版本回执，不阻塞发布完成。</li>
            <li>AI 摘要生成完成前，版本详情显示「待生成中」，完成后自动回填。</li>
            <li>若生成失败，可在版本详情中重新触发生成；首次发布按文件新增处理。</li>
          </ul>
        </div>
      )}

      <div className="pb-sum-note xs muted">
        跳过时由后台按文件差异生成规则摘要。首次发布按文件新增处理。
      </div>
    </Modal>
  );
}
