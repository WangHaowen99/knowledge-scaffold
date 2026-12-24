// 建议条（详设 6.10，F7）：规则表在后端（flow_state.suggest），这里只管拿哪一份、什么时候不显示、
// 点下去之前情况变了怎么办。
//
// - 对话流推来的和 FL-02 刷新取到的，取版本号（rev）大的那份；F7 之前的历史记录没有版本号，按 0 算
// - 助手在跑（排队、连接中）时不显示，自主构建的运行控制照常显示
// - 建议条发起的请求都带 from_suggestion；接口回 409 suggestion_stale 时带回重算后的一份，直接换上

const BUSY = ['running', 'connecting', 'queued'];

export function pickSuggestions(pushed, fetched) {
  if (!pushed) return fetched || null;
  if (!fetched) return pushed;
  return (fetched.rev || 0) > (pushed.rev || 0) ? fetched : pushed;
}

export function suggestionBarHidden(sug, sessionState) {
  if (sug?.mode === 'autobuild_controls') return false;
  // 会话状态可能比“去回答”先到，期间不要继续展示上一份流程建议。
  return BUSY.includes(sessionState) || sug?.mode === 'running'
    || (sessionState === 'waiting_user' && sug?.mode === 'normal');
}

// 会话已经停下，手里那份却还是「运行中」（推送丢了）：要重新取一份
export function needsRefetch(sug, sessionState) {
  return sug?.mode === 'running' && !BUSY.includes(sessionState);
}

export function suggestionsChanged({ type, data }) {
  if (type === 'autobuild.finished' || type === 'stream.reset') return true;
  if (type === 'flow.updated') return !!data?.suggestions_changed;
  if (type === 'project.updated') return !!data?.fields?.includes('build_mode');
  if (type !== 'inbox.updated') return false;
  return [data?.added, data?.removed, data?.changed].some(
    (ids) => ids?.some((id) => id.startsWith('review:') || id.startsWith('suspension:')),
  );
}

export function staleSuggestions(error) {
  return error?.code === 'suggestion_stale' ? error.details?.suggestions || null : null;
}

// 有效问题卡和命令的等待状态由服务端处理。卡片超时后，助手仍可能在正文中等待答复。
// 只看最后的直接请求，不把旧问题、引用、示例、可选帮助或任意问号当成阻断条件。
function asksForReply(text, timedOut) {
  const tail = text.replace(/^ *(```|~~~)[\s\S]*?^ *\1 *$/gm, '')
    .split('\n').filter((line) => !/^\s*>/.test(line)).join('\n')
    .replace(/[*_`]/g, '').trim().split(/\n\s*\n/).at(-1).slice(-320);
  if (!tail || /(?:如果需要|如有需要|如需|若需|不必|不用|无需|可选)/.test(tail)) return false;
  const request = /(?:^|[。！？\n，：])\s*(?:请[你您]?|[你您]|需要[你您])先?(?:告诉我|回复|回答|选择|选定|确认|决定|明确|补充)/.test(tail);
  const waiting = /(?:等待?|需要)[你您]的?(?:回复|回答|选择|确认|决定|补充)/.test(tail);
  const choice = /(?:选择?|采用|按|用)哪一?(?:个|种|项|条|套|边|方)|还是|是否/.test(tail);
  const conditional = /(?:后再|后才|才能继续|我就|我再|收到后|确认后|回复后|选择后)/.test(tail);
  if (request && (choice || conditional || timedOut)) return true;
  if (waiting && (conditional || timedOut)) return true;
  return timedOut && choice && /[？?]/.test(tail) && !/是否需要我/.test(tail);
}

function replyContext(state) {
  let reply = null;
  for (let i = state.order.length - 1; i >= 0; i--) {
    const key = state.order[i];
    const item = state.items[key];
    if (!item) continue;
    if (['user', 'interrupted', 'error', 'permission'].includes(item.kind)) break;
    if (item.kind === 'question') {
      if (!reply) return null;
      reply.timedOut = item.state === 'withdrawn' && item.withdrawn_reason === '等待回答超时';
      break;
    }
    if (item.kind === 'assistant' && !reply) {
      if (item.streaming || !item.text_md?.trim()) return null;
      reply = { key, text: item.text_md, timedOut: false };
    }
  }
  return reply;
}

// 仅给本轮最后一段完成的正文追加当前建议。工作过程、变更卡和旧轮次不重复显示。
export function replyNextStep(state, suggestions, nodes = []) {
  const step = suggestions?.primary;
  if (suggestions?.mode !== 'normal' || !['idle', 'closed'].includes(state.session.state)) return null;
  if (step && (step.disabled || !['send', 'navigate', 'start_node'].includes(step.action?.type))) return null;
  const reply = replyContext(state);
  if (!reply) return null;
  const { key, text, timedOut } = reply;
  if (asksForReply(text, timedOut)) {
    return {
      key, label: '回答问题', action: { type: 'focus_reply' },
      detail: timedOut ? '原问题卡已超时，请在下方输入框直接回复。' : '请在下方输入框回复上面的问题，助手收到后再继续。',
    };
  }
  if (!step?.label) return null;
  const reason = (suggestions.note || '').trim().replace(/[。！]+$/, '');
  const validating = step.action.command === '/ontology-validate';
  const trace = validating && nodes.find((n) => n.id === 'trace.trace' && ['stale', 'ready', 'not_ready'].includes(n.state));
  const detail = trace ? `${reason ? reason + '，' : ''}请先${step.id === 'refresh:core.validate' ? '重新' : ''}校验，通过后再进行场景模拟。`
    : reason ? reason + '。' : '';
  return { key, label: step.label, detail };
}

// 两处共享同一条下一步。等待文字答复时不并列推荐后续命令，也不触发已失效的问题卡。
export function suggestionsForReply(suggestions, nextStep) {
  if (nextStep?.action?.type !== 'focus_reply') return suggestions;
  return {
    ...suggestions, note: null, secondary: [],
    primary: { id: 'reply', label: nextStep.label, reason: nextStep.detail, icon: 'msg', action: nextStep.action },
  };
}

// 建议条上画什么：1 个主推、最多 2 个次选，按钮就是后端给的名字（节点名或变体名，不拼原因）；
// 说明行是后端给的 note（过期那一条的原因「对象有变化」等）。升级前留在历史里的「确认生效」（F3 起一轮结束就合入）不画
export function barItems(sug) {
  const live = (s) => s && s.action?.type !== 'merge_changeset';
  const items = [];
  if (live(sug?.primary)) items.push({ ...sug.primary, isPrimary: true });
  (sug?.secondary || []).filter(live).slice(0, 2).forEach((s) => items.push(s));
  return { items, note: sug?.note || null };
}
