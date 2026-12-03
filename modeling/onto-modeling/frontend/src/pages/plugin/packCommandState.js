import { isTaskActive, mergeTask, pageTask, taskPercent } from '../../state/commandTask.js';

export function receivePageTask(tasks, task, page) {
  return task?.origin?.page === page ? mergeTask(tasks, task) : tasks;
}

export function taskActivity(events, task) {
  const since = Date.parse(task?.started_at || '');
  for (const event of [...events].reverse()) {
    if (Number.isFinite(since) && Date.parse(event.ts) < since) continue;
    const data = event.data || {};
    if (event.type === 'subagent.updated' && data.progress_text) return { text: data.progress_text, at: Date.parse(event.ts) };
    if (['progress', 'progress.updated'].includes(event.type)) {
      const step = [...(data.steps || [])].reverse().find((item) => item.state === 'running');
      if (step?.text || data.desc) return { text: step?.text || data.desc, at: Date.parse(event.ts) };
    }
  }
  return null;
}

export function commandStatus(tasks, page, submission, session, activity) {
  const active = pageTask(tasks, page);
  const latest = [...tasks].sort((a, b) => String(b.started_at || '').localeCompare(String(a.started_at || '')))[0];
  const task = active || (submission?.state === 'submitting' ? null : tasks.find((item) => item.task_id === submission?.task?.task_id) || latest);
  const bound = task && session?.conversation_id === task.conversation_id ? session : null;
  const permission = isTaskActive(task) ? bound?.pending_permission || null : null;
  const state = active ? (permission || bound?.open_questions?.length ? 'waiting_user' : bound?.state === 'queued' ? 'queued' : task.state)
    : submission?.state === 'submitting' ? 'submitting' : task?.state || submission?.state;
  const labels = { submitting: '正在提交任务', queued: '任务排队中', running: '助手正在执行', waiting_user: '等待你的确认',
    done: '任务已完成', failed: '任务执行失败', interrupted: '任务已中断', cancelled: '任务已取消' };
  return { task, permission, state, title: labels[state] || '', active: !!active || state === 'submitting',
    percent: taskPercent(task),
    detail: state === 'submitting' ? '正在准备执行环境，请稍候。'
      : permission ? '请在下方允许或拒绝本次操作，处理后助手继续执行。'
        : state === 'waiting_user' ? '助手有业务问题需要回答，请打开工作台查看。'
          : state === 'queued' ? '等待可用的助手。'
            : task?.result?.summary || activity?.text || task?.step_label || '正在处理，进度会自动更新。' };
}
