// 数据表对照与缺数据的两个弹窗（schema free 模式第二批）：工作台的流程提示打开，发布页的缺数据小结复用缺数据弹窗。
// 已有结果可以在弹窗内更新；初次对照、交给助手等动作由宿主页面处理。
import { useEffect, useId, useMemo, useState } from 'react';
import { useApp, useProject } from '../../../app/context.js';
import { toast } from '../../../app/toast.jsx';
import { errorText } from '../../../api/errors.js';
import {
  Button, Chip, Icon, Modal, Note, Tabs,
} from '../../../ui/index.jsx';
import {
  defaultTab, downloadMissingCsv, earlierReconcileMessages, itemActions, itemSides, missingAsk, missingGroups, missingItems, missingName,
  reasonTag, reconcileAsk, reconcileSubmissions, reconcileTabs, tabItems,
} from './reconcileModel.js';
import '../../../styles/reconcile.css';

function useReconcile(skip) {
  const { api } = useApp();
  const { pid, subscribe } = useProject();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (skip) return undefined;
    return subscribe((event) => {
      if (event.type === 'workspace.changed' || event.type === 'flow.updated') setRevision((n) => n + 1);
    });
  }, [subscribe, skip]);
  useEffect(() => {
    if (skip) return undefined;
    let alive = true;
    api.schemaReconcile(pid).then((x) => {
      if (alive) { setData(x); setError(null); }
    }).catch((e) => alive && setError(e));
    return () => { alive = false; };
  }, [api, pid, skip, revision]);
  return { data, setData, error };
}

// 交给助手过的项：按钮换成「已交给助手」
function useSent(onAssistant) {
  const [sent, setSent] = useState(() => new Set());
  const ask = async (id, text) => {
    if (!(await onAssistant(text))) return;
    setSent((s) => new Set(s).add(id));
    toast('已交给助手', 'sparkle');
  };
  return [sent, ask];
}

function Sides({ item }) {
  const { left, right } = itemSides(item);
  return (
    <span className="rc-sides" title={item.evidence || undefined}>
      {left ? <span className="rc-side">{left}</span> : null}
      {left && right ? <Icon name="arrow" size={12} className="rc-arrow" /> : null}
      {right ? <span className="rc-side">{right}</span> : null}
    </span>
  );
}

function Status({ data, error }) {
  if (error) return <div className="note red"><Icon name="alert" /><div className="grow">{errorText(error)}</div></div>;
  if (!data) return <div className="rc-empty">读取中…</div>;
  return null;
}

export function ReconcileDialog({
  conversation, conversationId, historyBefore, initialTab, onClose, onAssistant, onRerun, onSupply,
}) {
  const { api } = useApp();
  const { pid } = useProject();
  const { data, setData, error } = useReconcile(false);
  const [tab, setTab] = useState(initialTab || null);
  const [busy, setBusy] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState(null);
  const [history, setHistory] = useState(null);
  const [historyError, setHistoryError] = useState(null);
  const [historyRetry, setHistoryRetry] = useState(0);
  useEffect(() => {
    if (historyBefore == null) return undefined;
    let alive = true;
    setHistoryError(null);
    earlierReconcileMessages(api, pid, conversationId, historyBefore, () => alive)
      .then((events) => { if (alive) setHistory({ cid: conversationId, before: historyBefore, events }); })
      .catch((e) => { if (alive) setHistoryError(e); });
    return () => { alive = false; };
  }, [api, pid, conversationId, historyBefore, historyRetry]);
  const staleHintId = useId();
  const historyReady = historyBefore == null || (history?.cid === conversationId && history.before === historyBefore);
  const historyBlocking = !historyReady && !['idle', 'error', 'closed'].includes(conversation.session?.state || 'idle');
  const earlier = historyReady && historyBefore != null ? history.events : undefined;
  const submissions = useMemo(() => reconcileSubmissions(conversation, earlier),
    [conversation.order, conversation.items, conversation.unseenDeliveries, conversation.session, conversation.lastTurnEndSeq, earlier]);
  const result = data?.result || null;
  const cur = tab || defaultTab(result);

  const refresh = async () => {
    setRefreshing(true);
    setRefreshError(null);
    try {
      const current = await api.refreshSchemaReconcile(pid);
      setData(current);
      setTab(initialTab || null);
      if (!current.stale) toast('对照结果已更新，可以继续处理', 'check');
    } catch (e) {
      setRefreshError(e);
    } finally {
      setRefreshing(false);
    }
  };

  const decide = async (item, value) => {
    setBusy(item.id);
    try {
      // 提示（待判断数）由项目流 flow.updated 带整份 notices 换掉
      setData(await api.decideSchemaReconcile(pid, [{ id: item.id, value }]));
    } catch (e) {
      toast(errorText(e), 'alert');
    } finally {
      setBusy('');
    }
  };
  const run = async (item, a, prompt) => {
    if (a.key === 'ask') {
      if (await onAssistant(prompt)) toast('已提交给助手', 'sparkle');
    } else if (a.key === 'supply') onSupply();
    else decide(item, a.value);
  };

  return (
    <Modal open onClose={onClose} icon="table" title="数据表对照" w={760} foot={<Button onClick={onClose}>关闭</Button>}>
      <Status data={data} error={error} />
      {data && !result ? (
        <div className="rc-empty">
          <div>还没有对照结果</div>
          <Button kind="primary" size="sm" icon="play" className="mt8" onClick={onRerun}>对照数据表</Button>
        </div>
      ) : null}
      {result ? (
        <>
          {historyError ? <Note tone="red"><span role="alert">{errorText(historyError)}</span><Button size="xs" onClick={() => setHistoryRetry((n) => n + 1)}>重试</Button></Note> : null}
          {historyBlocking && !historyError ? <div className="sm muted mb12"><progress aria-label="核对本轮提交记录" /> 正在核对本轮提交记录…</div> : null}
          {data.stale ? (
            <div className="mb12">
              <Note tone="amber">
                <span id={staleHintId}>当前数据表或本体与上次对照时不同。请更新对照结果，再逐项处理。</span>
              </Note>
              <Button kind="primary" size="sm" icon="refresh" className="mt8" aria-describedby={staleHintId}
                disabled={refreshing} onClick={refresh}>{refreshing ? '更新中…' : '更新对照结果'}</Button>
              {refreshError ? <Note tone="red" className="mt8"><span role="alert">{errorText(refreshError)}</span></Note> : null}
            </div>
          ) : null}
          <Tabs items={reconcileTabs(result).map((t) => [t.id, t.title, t.count])} value={cur} onChange={setTab} />
          <div className="rc-list">
            {tabItems(result, cur).map((item) => {
              const tag = reasonTag(item);
              const prompt = itemActions(item).some((a) => a.key === 'ask') ? reconcileAsk(item) : null;
              const submission = submissions.get(prompt);
              const actions = itemActions(item, { stale: data.stale, submission, sessionState: conversation.session?.state });
              return (
                <div key={item.id} className="rc-row">
                  <Sides item={item} />
                  <span className="rc-tag">{tag ? <Chip sm tone={tag.tone}>{tag.text}</Chip> : null}</span>
                  <span className="rc-acts">
                    {actions.map((a, i) => (
                      <Button key={a.key} size="xs" kind={i === 0 ? 'soft' : 'ghost'}
                        disabled={a.disabled || busy === item.id || (a.key === 'ask' && (!conversation.loaded || historyBlocking))}
                        onClick={() => run(item, a, prompt)}>{a.key === 'ask' && submission === 'submitting' ? '提交中…' : a.label}</Button>
                    ))}
                  </span>
                </div>
              );
            })}
            {tabItems(result, cur).length ? null : <div className="rc-empty">无</div>}
          </div>
        </>
      ) : null}
    </Modal>
  );
}

// 缺数据：给了 items（发布页 PB-01 带的那一份）就直接用，否则自己读对照结果；知识包发布单独成行。
export function MissingDataDialog({
  items: given, onClose, onAssistant, onSupply, onPublish,
}) {
  const { data, error } = useReconcile(!!given);
  const [sent, ask] = useSent(onAssistant);
  const items = given || (data ? missingItems(data.result) : null);
  const buttons = (item) => (sent.has(item.id) ? <span className="rc-sent">已交给助手</span> : (
    <span className="rc-acts">
      <Button size="xs" kind="soft" icon="upload" onClick={onSupply}>补数据</Button>
      <Button size="xs" kind="ghost" onClick={() => ask(item.id, missingAsk(item, 'derive'))}>改为派生</Button>
      <Button size="xs" kind="ghost" onClick={() => ask(item.id, missingAsk(item, 'drop'))}>删掉</Button>
    </span>
  ));
  return (
    <Modal
      open onClose={onClose} icon="db" title={items ? `缺 ${items.length} 项数据` : '缺数据'} w={720}
      foot={(
        <div className="rc-footer-actions">
          <div className="rc-footer-export"><Button icon="download" disabled={!items?.length} onClick={() => downloadMissingCsv(items)}>导出清单</Button></div>
          {onPublish ? <div className="rc-footer-publish"><span>知识包发布</span><Button kind="primary" icon="upload" onClick={onPublish}>去发布</Button></div> : null}
        </div>
      )}
    >
      {given ? null : <Status data={data} error={error} />}
      {items && !items.length ? <div className="rc-empty">无</div> : null}
      {items ? missingGroups(items).map((g) => (
        <div key={g.object} className="md-group">
          <div className="rc-row md-obj">
            <span className="rc-sides"><span className="rc-side" title={g.item?.evidence || undefined}>{g.object || '其他'}</span></span>
            {g.item ? buttons(g.item) : null}
          </div>
          {g.rows.map((it) => (
            <div key={it.id} className="rc-row md-attr">
              <span className="rc-sides"><span className="rc-side" title={it.evidence || undefined}>{missingName(it).attribute}</span></span>
              {buttons(it)}
            </div>
          ))}
        </div>
      )) : null}
    </Modal>
  );
}

export default function ReconcileDialogs({ kind, conversation, conversationId, historyBefore, initialTab, ...props }) {
  if (kind === 'schema_reconcile') return <ReconcileDialog conversation={conversation} conversationId={conversationId} historyBefore={historyBefore} initialTab={initialTab} {...props} />;
  if (kind === 'missing_data') return <MissingDataDialog {...props} />;
  return null;
}
