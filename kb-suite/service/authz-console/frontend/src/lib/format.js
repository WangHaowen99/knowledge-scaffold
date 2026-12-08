export const DEFAULT_CURL_NOTE =
  '尚未发起经 kb-gateway 的知识库调用。点击上方“查看该后端”或在“按库测试与检索”中发起一次请求后，这里会显示等价的 curl 命令与请求头说明。';

function pad2(n) {
  return String(n).padStart(2, '0');
}

export function formatLocalTime(input) {
  const dt = input instanceof Date ? input : (input ? new Date(input) : new Date());
  if (Number.isNaN(dt.getTime())) return String(input || '-');
  return `${dt.getFullYear()}-${pad2(dt.getMonth() + 1)}-${pad2(dt.getDate())} `
    + `${pad2(dt.getHours())}:${pad2(dt.getMinutes())}:${pad2(dt.getSeconds())}`;
}

export function formatIdentityText(view) {
  if (!view) return '未知身份';
  if (view.mode === 'user' && view.username) {
    return view.label && view.label !== view.username
      ? `${view.label}（${view.username}）`
      : view.username;
  }
  return '不带用户令牌';
}

export function formatAccessDecision(row) {
  if (!row) return '-';
  if (row.decision_label) return row.decision_label;
  if (row.decision === true) return '允许';
  if (row.decision === false) return '拒绝';
  if (typeof row.result_count === 'number') return `结果 ${row.result_count} 个库`;
  return '-';
}

export function mergeBackendKbs(visibleKbs, matrixRows) {
  const visibleMap = new Map();
  for (const kb of (visibleKbs || [])) {
    visibleMap.set(kb.id, kb);
  }
  const merged = [];
  const seen = new Set();
  for (const row of (matrixRows || [])) {
    seen.add(row.kb_id);
    merged.push({
      kb_id: row.kb_id,
      kb_name: row.kb_name || visibleMap.get(row.kb_id)?.name || row.kb_id,
      visible: visibleMap.has(row.kb_id),
      decisions: row.decisions || null,
    });
  }
  for (const kb of (visibleKbs || [])) {
    if (seen.has(kb.id)) continue;
    seen.add(kb.id);
    merged.push({
      kb_id: kb.id,
      kb_name: kb.name || kb.id,
      visible: true,
      decisions: null,
    });
  }
  return merged;
}

export function clearTestResultsState() {
  return { read: null, write: null, search: null };
}

export function getIdentityPanelState(selectedMode, currentIdentity, gatewayMode) {
  const isAnonymousSelected = selectedMode === 'anonymous';
  const activeIsUser = currentIdentity?.mode === 'user' && Boolean(currentIdentity?.username);
  const activeTagText = activeIsUser
    ? `当前：${formatIdentityText(currentIdentity)}`
    : '当前：不带用户令牌';
  const anonymousHint = gatewayMode === 'shadow'
    ? '请求只带服务密钥，shadow 模式下网关会记录未带令牌访问（unauthenticated），不拦截。'
    : gatewayMode === 'off'
      ? '请求只带服务密钥，off 模式下网关直接透传请求。'
      : '请求只带服务密钥，enforce 下访问 WeKnora 会被拒绝（401）';
  return {
    isAnonymousSelected,
    accountAreaDisabled: isAnonymousSelected,
    anonymousHint,
    activeIsUser,
    activeTagText,
  };
}

export function getPresetSummaryInfo(username, summaryState) {
  if (!username) {
    return {
      summary: '请选择预设账号',
      kbs: [],
      linked: false,
      accessibleCount: 0,
      totalCount: 0,
    };
  }
  if (summaryState?.loading) {
    return {
      summary: '正在读取权限摘要...',
      kbs: [],
      linked: false,
      accessibleCount: 0,
      totalCount: 0,
    };
  }
  if (summaryState && summaryState.configured === false) {
    return {
      summary: '未配置，无法预先查看',
      kbs: [],
      linked: false,
      accessibleCount: 0,
      totalCount: 0,
    };
  }
  const item = summaryState?.accounts?.[username];
  if (!item) {
    return {
      summary: '暂无权限摘要',
      kbs: [],
      linked: false,
      accessibleCount: 0,
      totalCount: 0,
    };
  }
  return {
    summary: item.summary || '暂无权限摘要',
    kbs: Array.isArray(item.kbs) ? item.kbs : [],
    linked: Boolean(item.linked),
    accessibleCount: Number(item.accessible_count || 0),
    totalCount: Number(item.total_count || 0),
  };
}

const CIRCLED_NUMS = [
  '①', '②', '③', '④', '⑤', '⑥', '⑦', '⑧', '⑨', '⑩',
  '⑪', '⑫', '⑬', '⑭', '⑮', '⑯', '⑰', '⑱', '⑲', '⑳',
];

const BACKEND_SERVICE_FALLBACKS = {
  weknora: 'weknora-adapter',
  da: 'da-kb-adapter',
  dap: 'da-kb-adapter',
  'kb-service': 'kb-service',
};

export function resolveBackendServiceName(backend) {
  if (!backend) return '';
  if (backend.service_name) return backend.service_name;
  const bid = backend.id || '';
  return BACKEND_SERVICE_FALLBACKS[bid] || bid;
}

export function formatStepBadge(stepNum) {
  if (stepNum >= 1 && stepNum <= CIRCLED_NUMS.length) {
    return CIRCLED_NUMS[stepNum - 1];
  }
  return `(${stepNum})`;
}

export function formatNodeName(nodeId, backends = []) {
  if (!nodeId) return '未知节点';
  switch (nodeId) {
    case 'console':
      return '验收页';
    case 'auth_server':
      return 'auth-server';
    case 'gateway':
      return 'kb-gateway';
    case 'authz':
      return '权限服务';
    case 'openfga':
      return 'OpenFGA';
    case 'weknora':
      return 'WeKnora';
    default:
      if (nodeId.startsWith('backend:')) {
        const bid = nodeId.slice('backend:'.length);
        const found = (backends || []).find((b) => b.id === bid);
        if (found) {
          return resolveBackendServiceName(found);
        }
        return BACKEND_SERVICE_FALLBACKS[bid] || bid;
      }
      return nodeId;
  }
}

export function traceToAnimationSteps(trace, backends = []) {
  const rawSteps = Array.isArray(trace?.steps) ? trace.steps : [];
  if (!rawSteps.length) {
    return {
      actionTitle: trace?.action_title || '',
      blocked: Boolean(trace?.blocked),
      blockedAt: trace?.blocked_at || null,
      inferred: Boolean(trace?.inferred),
      note: trace?.note || '',
      totalDurationMs: 0,
      steps: [],
    };
  }
  const count = rawSteps.length;
  const targetTotalMs = count === 1
    ? 800
    : count > 6
      ? Math.min(3600, Math.max(2400, count * 280))
      : Math.min(2800, Math.max(2000, count * 420));
  const perStepMs = Math.round(targetTotalMs / count);

  const steps = rawSteps.map((s, idx) => {
    const stepNum = s.step || idx + 1;
    const fromLabel = formatNodeName(s.from, backends);
    const toLabel = formatNodeName(s.to, backends);
    const route = s.from === s.to ? fromLabel : `${fromLabel} → ${toLabel}`;
    const badge = formatStepBadge(stepNum);
    const resultPart = s.result ? ` → ${s.result}` : '';
    return {
      step: stepNum,
      badge,
      from: s.from,
      to: s.to,
      fromLabel,
      toLabel,
      label: s.label || '',
      result: s.result || '',
      status: s.status || 'ok',
      dashed: Boolean(s.dashed),
      requestIndex: s.request_index || null,
      requestTitle: s.request_title || '',
      durationMs: perStepMs,
      text: `${badge} ${route}：${s.label || ''}${resultPart}`,
    };
  });

  return {
    actionTitle: trace?.action_title || '',
    blocked: Boolean(trace?.blocked),
    blockedAt: trace?.blocked_at || null,
    inferred: Boolean(trace?.inferred),
    note: trace?.note || '',
    totalDurationMs: perStepMs * steps.length,
    steps,
  };
}

