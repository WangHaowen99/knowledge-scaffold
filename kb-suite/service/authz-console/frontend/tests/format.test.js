import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  clearTestResultsState,
  formatAccessDecision,
  formatIdentityText,
  formatLocalTime,
  formatNodeName,
  formatStepBadge,
  getIdentityPanelState,
  getPresetSummaryInfo,
  mergeBackendKbs,
  traceToAnimationSteps,
} from '../src/lib/format.js';
import { ACCENTS, LIGHT, STATUS, antdTokens } from '../src/theme.js';

test('主题色源与 antd token 保持一致', () => {
  const tokens = antdTokens();
  assert.equal(tokens.colorPrimary, ACCENTS.blue.primary);
  assert.equal(tokens.colorSuccess, STATUS.success);
  assert.equal(tokens.colorWarning, STATUS.warning);
  assert.equal(tokens.colorError, STATUS.error);
  assert.equal(tokens.colorBgLayout, LIGHT.page);
  assert.equal(tokens.colorBgContainer, LIGHT.card);
  assert.equal(tokens.borderRadius, 8);
});

test('身份文案与清空测试结果状态', () => {
  assert.equal(formatIdentityText({ mode: 'anonymous' }), '不带用户令牌');
  assert.equal(formatIdentityText({ mode: 'user', username: 'u_editor', label: '示例编辑' }), '示例编辑（u_editor）');
  assert.equal(formatIdentityText({ mode: 'user', username: 'u_editor', label: 'u_editor' }), 'u_editor');
  assert.deepEqual(clearTestResultsState(), { read: null, write: null, search: null });
});

test('二选一身份面板状态与 enforce 提示', () => {
  const anonState = getIdentityPanelState(
    'anonymous',
    { mode: 'anonymous' },
    'enforce',
  );
  assert.equal(anonState.isAnonymousSelected, true);
  assert.equal(anonState.accountAreaDisabled, true);
  assert.equal(anonState.activeIsUser, false);
  assert.equal(anonState.activeTagText, '当前：不带用户令牌');
  assert.match(anonState.anonymousHint, /401/);

  const userState = getIdentityPanelState(
    'user',
    { mode: 'user', username: 'u_li', label: 'u_li' },
    'enforce',
  );
  assert.equal(userState.isAnonymousSelected, false);
  assert.equal(userState.accountAreaDisabled, false);
  assert.equal(userState.activeIsUser, true);
  assert.equal(userState.activeTagText, '当前：u_li');
});

test('预设账号权限摘要读取与降级文案', () => {
  assert.equal(getPresetSummaryInfo('u_li', { loading: true }).summary, '正在读取权限摘要...');
  assert.equal(
    getPresetSummaryInfo('u_li', { loading: false, configured: false, accounts: {} }).summary,
    '未配置，无法预先查看',
  );
  const info = getPresetSummaryInfo('u_li', {
    loading: false,
    configured: true,
    accounts: {
      u_li: {
        summary: 'authzfx-l：访客；可访问 2/5 个库',
        linked: true,
        accessible_count: 2,
        total_count: 5,
        kbs: [{ kb_id: 'wk_1', kb_name: '示例库', highest_role: '访客' }],
      },
    },
  });
  assert.equal(info.linked, true);
  assert.equal(info.accessibleCount, 2);
  assert.equal(info.totalCount, 5);
  assert.equal(info.kbs.length, 1);
});

test('访问记录判定与本地时间格式化', () => {
  assert.equal(formatAccessDecision({ decision: true }), '允许');
  assert.equal(formatAccessDecision({ decision: false }), '拒绝');
  assert.equal(formatAccessDecision({ decision: null, result_count: 0 }), '结果 0 个库');
  assert.equal(formatAccessDecision({ decision: null, result_count: 3 }), '结果 3 个库');

  const formatted = formatLocalTime('2026-12-01T10:01:02.123456Z');
  assert.match(formatted, /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
});

test('后端知识库与判定矩阵合并为单表行', () => {
  const rows = mergeBackendKbs(
    [{ id: 'wk_a', name: '库 A' }, { id: 'wk_c', name: '库 C' }],
    [
      { kb_id: 'wk_a', kb_name: '库 A', decisions: { 'kb.view': true } },
      { kb_id: 'wk_b', kb_name: '库 B', decisions: { 'kb.view': false } },
    ],
  );
  assert.deepEqual(
    rows.map((r) => [r.kb_id, r.visible, Boolean(r.decisions)]),
    [
      ['wk_a', true, true],
      ['wk_b', false, true],
      ['wk_c', true, false],
    ],
  );
});

test('trace 转换为动画步骤与节点名称格式化', () => {
  assert.equal(formatStepBadge(1), '①');
  assert.equal(formatStepBadge(6), '⑥');
  assert.equal(formatStepBadge(11), '⑪');
  assert.equal(formatStepBadge(21), '(21)');

  const backends = [{ id: 'weknora', label: 'WeKnora', service_name: 'weknora-adapter' }];
  assert.equal(formatNodeName('backend:weknora', backends), 'weknora-adapter');
  assert.equal(formatNodeName('weknora', backends), 'WeKnora');
  assert.equal(formatNodeName('openfga', backends), 'OpenFGA');

  const timeline = traceToAnimationSteps(
    {
      action_title: '读取知识库 wk_1',
      blocked: false,
      blocked_at: null,
      inferred: false,
      steps: [
        { step: 1, from: 'console', to: 'gateway', label: 'GET /v1/kbs/wk_1', result: '', status: 'ok', request_title: '请求 1：库详情' },
        { step: 2, from: 'gateway', to: 'auth_server', label: '验签（公钥缓存）', result: '验签通过', status: 'cached', dashed: true, request_title: '请求 1：库详情' },
        { step: 3, from: 'gateway', to: 'authz', label: '判定 u_li 能否元信息 wk_1', result: '允许', status: 'ok', request_title: '请求 1：库详情' },
        { step: 4, from: 'authz', to: 'openfga', label: 'OpenFGA 校验关系（元信息 wk_1）', result: '允许', status: 'ok', request_title: '请求 1：库详情' },
        { step: 5, from: 'gateway', to: 'backend:weknora', label: '转发请求', result: '', status: 'ok', request_title: '请求 1：库详情' },
        { step: 6, from: 'backend:weknora', to: 'weknora', label: '调用 WeKnora 接口', result: 'HTTP 200', status: 'ok', request_title: '请求 1：库详情' },
        { step: 7, from: 'gateway', to: 'gateway', label: 'GET /v1/kbs/wk_1/documents', result: '继续处理', status: 'ok', request_title: '请求 2：文档列表' },
      ],
    },
    backends,
  );
  assert.equal(timeline.steps.length, 7);
  assert.ok(timeline.totalDurationMs >= 2000 && timeline.totalDurationMs <= 3600);
  assert.equal(timeline.steps[0].badge, '①');
  assert.equal(timeline.steps[0].requestTitle, '请求 1：库详情');
  assert.equal(timeline.steps[6].requestTitle, '请求 2：文档列表');
  assert.equal(timeline.steps[4].text, '⑤ kb-gateway → weknora-adapter：转发请求');
  assert.equal(timeline.steps[5].text, '⑥ weknora-adapter → WeKnora：调用 WeKnora 接口 → HTTP 200');
});
