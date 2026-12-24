// 与 ontology-trace-interactive.md 的两种提问格式对应。仅识别消息首行，普通回答仍按原文显示。
export const SIMULATION_REPLY = '按推荐条件模拟';

export function simulationPrompt(text) {
  const source = text?.trim();
  const title = /^#{2,4}[ \t]+请(确认|补充)模拟条件[ \t]*\r?\n/.exec(source);
  if (!title) return null;
  const section = /^#{2,4}[ \t]+查看数据依赖[ \t]*\r?$/m.exec(source);
  const body = section ? source.slice(0, section.index).trimEnd() : source;
  const dependencies = section ? source.slice(section.index + section[0].length).trim() : '';
  return { body, dependencies, confirm: title[1] === '确认' };
}

// 进度组的「完成」只表示工具步骤收尾。只在本轮最后一条完整提问仍待回复时替换显示。
export function pendingSimulation(state) {
  if (!['idle', 'closed', 'waiting_user'].includes(state.session.state)) return null;
  let pending = null;
  for (let i = state.order.length - 1; i >= 0; i--) {
    const key = state.order[i];
    const item = state.items[key];
    if (!item) continue;
    if (['user', 'interrupted', 'error', 'question', 'permission'].includes(item.kind)) break;
    if (item.kind === 'progress') {
      if (!pending || !['done', 'waiting'].includes(item.state)) break;
      return { ...pending, progressKey: key };
    }
    if (item.kind !== 'assistant' || pending) continue;
    const prompt = !item.streaming && simulationPrompt(item.text_md);
    if (!prompt) return null;
    pending = {
      status: prompt.confirm ? '等待确认模拟条件' : '等待补充模拟条件',
      reply: prompt.confirm && prompt.body.includes(SIMULATION_REPLY) ? SIMULATION_REPLY : null,
    };
  }
  return pending;
}
