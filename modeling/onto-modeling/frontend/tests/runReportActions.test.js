import assert from 'node:assert/strict';
import { test } from 'node:test';
import { acknowledgeReport } from '../src/pages/workbench/runReportActions.js';

test('completed report acknowledges the run before reading the project and companion conversation', async () => {
  const calls = [];
  const result = await acknowledgeReport({
    async acknowledgeAutobuild(pid, run) { calls.push([pid, run]); },
    async project() { calls.push('project'); return { build_mode: 'L2' }; },
    async conversations() { calls.push('conversations'); return { items: [{ id: 'run', kind: 'autobuild' }, { id: 'default' }] }; },
  }, 'project_demo', 'run_demo');
  assert.deepEqual(calls, [['project_demo', 'run_demo'], 'project', 'conversations']);
  assert.equal(result.project.build_mode, 'L2');
  assert.equal(result.conversation.id, 'default');
});

test('server mode is preserved if another autonomous run is active', async () => {
  const result = await acknowledgeReport({
    async acknowledgeAutobuild() {}, async project() { return { build_mode: 'L4' }; },
    async conversations() { return { items: [] }; },
  }, 'project_demo', 'old_run');
  assert.equal(result.project.build_mode, 'L4');
});

test('failed acknowledgement never proceeds as if the mode switch succeeded', async () => {
  await assert.rejects(acknowledgeReport({
    async acknowledgeAutobuild() { throw new Error('run still active'); },
    async project() { assert.fail('must not read project'); },
  }, 'project_demo', 'run_demo'), /run still active/);
});
