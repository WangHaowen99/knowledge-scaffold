// Synthetic object-coverage notice contract; no real project data.
import test from 'node:test';
import assert from 'node:assert/strict';
import { mergeFlow, noticeView } from '../src/state/flow.js';

const recoveryNotice = {
  kind: 'object_coverage_recovery',
  count: 1,
  text: '对象覆盖证据待核验/恢复，不代表已经确认缺少对象。',
  action: { type: 'navigate', page: 'resources' },
  actions: [{ label: '核对资料', type: 'navigate', page: 'resources' }],
};

test('coverage recovery notice is visible and navigates to current project materials', () => {
  const notice = noticeView(recoveryNotice);
  assert.equal(notice.kind, 'object_coverage_recovery');
  assert.match(notice.text, /待核验\/恢复/);
  assert.deepEqual(notice.buttons.map((button) => [button.label, button.kind, button.action.page]), [
    ['核对资料', 'navigate', 'resources'],
  ]);
  assert.deepEqual(notice.standaloneButtons, []);
});

test('recovered evidence removes the notice on the next flow update', () => {
  const flow = { nodes: [], slices: [], notices: [recoveryNotice] };
  const recovered = mergeFlow(flow, { notices_changed: true, notices: [] });
  assert.deepEqual(recovered.notices, []);
  assert.deepEqual(flow.notices, [recoveryNotice]);
});
