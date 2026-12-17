import assert from 'node:assert/strict';
import test from 'node:test';
import { selectedPluginProject } from '../src/pages/plugins/projectSelection.js';

const projects = [{ id: 'project_a', name: '项目一' }, { id: 'project_b', name: '项目二' }];

test('全局插件入口不从上次选择或列表首项推断项目', () => {
  assert.equal(selectedPluginProject(projects, ''), null);
  assert.equal(selectedPluginProject(projects, undefined), null);
});

test('项目入口与显式选择只接受当前账号可见的项目', () => {
  assert.equal(selectedPluginProject(projects, 'project_b'), 'project_b');
  assert.equal(selectedPluginProject(projects, 'project_a'), 'project_a');
  assert.equal(selectedPluginProject(projects, 'removed'), null);
  assert.equal(selectedPluginProject(null, 'project_a'), null);
});
