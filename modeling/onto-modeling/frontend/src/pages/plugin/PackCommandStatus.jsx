import { useCallback, useEffect, useRef, useState } from 'react';
import { useApp, useProject } from '../../app/context.js';
import { navigate, pagePath } from '../../app/router.js';
import { errorText } from '../../api/errors.js';
import { Button, Note } from '../../ui/index.jsx';
import { pageTask } from '../../state/commandTask.js';
import { PermissionCard } from '../workbench/questions.jsx';
import { commandStatus, receivePageTask, taskActivity } from './packCommandState.js';

// 平台宿主承接页面任务和授权，iframe 不获得对话内容或授权接口。
export function usePackCommandStatus(page) {
  const { api, services } = useApp();
  const { pid, subscribe } = useProject();
  const [tasks, setTasks] = useState([]);
  const [submission, setSubmission] = useState(null);
  const [session, setSession] = useState(null);
  const [error, setError] = useState('');
  const [activity, setActivity] = useState(null);
  const receive = useCallback((task) => setTasks((prev) => receivePageTask(prev, task, page)), [page]);
  const change = useCallback((value) => {
    setSubmission(value); setError('');
    if (value.task) receive(value.task);
  }, [receive]);
  const active = pageTask(tasks, page);
  const cid = active?.conversation_id;
  const refreshRef = useRef(null);

  useEffect(() => {
    let live = true;
    setTasks([]); setSubmission(null); setSession(null); setError('');
    api.commandTasks(pid, { origin_page: page }).then((result) => {
      if (live) setTasks((prev) => prev.reduce((list, task) => receivePageTask(list, task, page), result.items));
    }).catch((failure) => { if (live) setError(errorText(failure)); });
    return () => { live = false; };
  }, [api, pid, page]);
  useEffect(() => subscribe((env) => {
    if (env.type === 'command.progress') receive(env.data);
    if (env.type === 'conversation.updated' && env.data?.conversation?.id === cid) refreshRef.current?.();
  }), [subscribe, receive, cid]);

  useEffect(() => {
    setActivity(null);
    if (!cid) { setSession(null); return undefined; }
    let live = true; let loading = false; let queued = false; let closeStream;
    let historySeq = null; let historyItems = [];
    // 快照确认仍有效的请求，历史只补操作描述；之后从快照末尾接实时流。
    const refresh = async () => {
      if (loading) { queued = true; return; }
      loading = true;
      try {
        const snapshot = await api.conversationState(pid, cid);
        if (snapshot.last_seq !== historySeq) {
          const history = await api.messages(pid, cid, { limit: 200 });
          historyItems = history.items; historySeq = snapshot.last_seq;
        }
        let pending = snapshot.pending_permission;
        if (pending) {
          const event = historyItems.find((item) => item.type === 'permission.requested' && item.data?.request_id === pending.request_id);
          pending = { ...event?.data, ...pending };
        }
        if (!live) return;
        const current = taskActivity(historyItems, active);
        if (current) setActivity((prev) => !prev || current.at >= prev.at ? current : prev);
        setSession({ ...snapshot, pending_permission: pending }); setError('');
        if (!closeStream) closeStream = services.openStream({
          kind: 'conversation', lastId: snapshot.last_seq,
          url: (query) => api.conversationEventsUrl(pid, cid, query),
          onReset: () => refresh(),
          onEvent: (env) => {
            if (!live) return;
            const current = taskActivity([env], active);
            if (current) setActivity((prev) => !prev || current.at >= prev.at ? current : prev);
            if (env.type === 'permission.requested') {
              setSession((prev) => ({ ...prev, conversation_id: cid, pending_permission: env.data }));
            } else if (env.type === 'permission.resolved') {
              setSession((prev) => prev?.pending_permission?.request_id === env.data.request_id ? { ...prev, pending_permission: null } : prev);
              refresh();
            } else if (['session.state', 'session.idle', 'question.asked', 'question.answered', 'question.withdrawn'].includes(env.type)) refresh();
          },
        });
      } catch (failure) { if (live) setError(errorText(failure)); }
      finally { loading = false; if (live && queued) { queued = false; refresh(); } }
    };
    refreshRef.current = refresh;
    refresh();
    const timer = setInterval(refresh, 3000);
    return () => { live = false; clearInterval(timer); closeStream?.(); refreshRef.current = null; };
  }, [api, services, pid, cid, active?.task_id]);
  const reply = useCallback(async (requestId, behavior) => {
    try {
      await api.replyPermission(pid, cid, requestId, { behavior });
      setSession((prev) => prev?.pending_permission?.request_id === requestId ? { ...prev, pending_permission: null } : prev);
    } catch (failure) { setError(errorText(failure)); }
    finally { refreshRef.current?.(); }
  }, [api, pid, cid]);
  const stop = useCallback(async () => {
    try {
      await api.interrupt(pid, cid);
      const result = await api.commandTasks(pid, { origin_page: page, state: 'queued,running,waiting_user,done,failed,interrupted,cancelled' });
      setTasks(result.items); setSession(null); setError('');
    } catch (failure) { setError(errorText(failure)); }
  }, [api, pid, cid, page]);
  return { ...commandStatus(tasks, page, submission, session, activity), submission, error, change, reply, stop };
}

export default function PackCommandStatus({ status }) {
  const { pid } = useProject();
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!status.active) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [status.active]);
  if (!status.title && !status.error) return null;
  const seconds = status.task?.started_at ? Math.max(0, Math.floor((now - Date.parse(status.task.started_at)) / 1000)) : null;
  return (
    <section className="pk-task" aria-label="插件任务进度">
      <div className="row g12">
        {status.active && !status.permission ? <span className="spin" aria-hidden="true" /> : null}
        <div className="grow" role="status" aria-live="polite"><b>{status.title}</b><div className="xs mt4">{status.detail}</div></div>
        {seconds !== null && status.active ? <span className="xs muted">已用时 {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')}</span> : null}
        {status.task?.conversation_id ? <Button size="sm" onClick={() => navigate(pagePath('wb-l2', pid), { c: status.task.conversation_id })}>查看对话</Button> : null}
        {status.task && status.active ? <Button size="sm" onClick={status.stop}>停止任务</Button> : null}
      </div>
      {status.active && status.percent !== null ? <progress max="100" value={status.percent} aria-label="任务完成进度" /> : null}
      {status.error || status.submission?.error ? <Note tone="red"><span role="alert">{status.error || status.submission.error}</span></Note> : null}
      {status.permission ? <div className="pk-task-permission"><PermissionCard key={status.permission.request_id} item={status.permission} onReply={status.reply} /></div> : null}
    </section>
  );
}
