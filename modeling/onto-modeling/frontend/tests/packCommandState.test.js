import assert from 'node:assert/strict';
import test from 'node:test';
import { commandStatus, receivePageTask, taskActivity } from '../src/pages/plugin/packCommandState.js';

const page = 'pack-demo--catalog';
const task = { task_id: 'task-alpha', origin: { page }, state: 'running', conversation_id: 'conversation-alpha', percent: null };

test('提交尚未返回时立即显示准备状态，不等待任务列表读取', () => {
  const status = commandStatus([], page, { state: 'submitting' }, null);
  assert.equal(status.state, 'submitting');
  assert.equal(status.active, true);
  assert.equal(status.title, '正在提交任务');
  assert.equal(status.percent, null);
  const previous = { ...task, state: 'done', percent: 100 };
  const next = commandStatus([previous], page, { state: 'submitting' }, null);
  assert.equal(next.state, 'submitting');
  assert.equal(next.percent, null);
});

test('只处理当前插件页任务，授权绑定任务所属对话，保留真实未知进度', () => {
  const tasks = receivePageTask([], task, page);
  assert.equal(receivePageTask(tasks, { ...task, origin: { page: 'other' } }, page), tasks);
  const permission = { request_id: 'permission-alpha', description: '合成操作' };
  let status = commandStatus(tasks, page, null, { conversation_id: 'other', pending_permission: permission });
  assert.equal(status.permission, null);
  status = commandStatus(tasks, page, null, { conversation_id: task.conversation_id, pending_permission: permission });
  assert.equal(status.state, 'waiting_user');
  assert.equal(status.permission, permission);
  assert.equal(status.percent, null);
});

test('终态清除操作授权，提交失败结束忙碌状态', () => {
  const done = { ...task, state: 'done', percent: 100 };
  const status = commandStatus([done], page, { state: 'submitted', task }, { conversation_id: task.conversation_id, pending_permission: { request_id: 'old' } });
  assert.equal(status.active, false);
  assert.equal(status.permission, null);
  assert.equal(status.state, 'done');
  assert.equal(commandStatus([done], page, null, null).state, 'done');
  assert.equal(commandStatus([], page, { state: 'failed' }, null).active, false);
});

test('进度取本次任务的最新步骤，不沿用上一轮历史', () => {
  const current = { ...task, started_at: '2026-11-17T09:00:00Z' };
  const events = [
    { type: 'subagent.updated', ts: '2026-11-17T08:00:00Z', data: { progress_text: '旧步骤' } },
    { type: 'subagent.updated', ts: '2026-11-17T09:01:00Z', data: { progress_text: '读取合成规则清单' } },
  ];
  assert.equal(taskActivity(events, current).text, '读取合成规则清单');
  assert.equal(taskActivity(events.slice(0, 1), current), null);
  assert.equal(commandStatus([current], page, null, null, taskActivity(events, current)).detail, '读取合成规则清单');
});
