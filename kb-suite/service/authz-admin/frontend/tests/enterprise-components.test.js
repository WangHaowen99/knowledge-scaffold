// Render real React components with synthetic scoped overview responses.
// Vite transforms the same JSX as the application without listening on a port.
import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { resourceNames } from '../src/enterprise/management.js';
import { example } from './fixtures/enterprise.js';

const vite = await createServer({
  configFile: false,
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
  esbuild: { jsx: 'automatic' },
});
after(() => vite.close());

async function render(page, data = example, extra = {}) {
  const [file, name = 'default'] = page.split('.');
  const component = (await vite.ssrLoadModule('/src/enterprise/' + file + '.jsx'))[name];
  const space = data.spaces[0];
  const libraries = data.kbs.filter((k) => k.space_id === space?.space_id);
  const markup = renderToStaticMarkup(createElement(component, {
    data, names: resourceNames(data), space, libraries, library: libraries[0], ...extra,
  }));
  return markup.replace(/<[^>]+>/g, '');
}

test('DA access list permits editing admin grants and only revoking owner shares', async () => {
  const result = await render('Libraries');
  assert.match(result, /所有者共享/);
  assert.match(result, /历史版本 v1/);
  assert.equal(result.match(/移除/g).length, 2);
  assert.equal(result.match(/修改/g).length, 2);
  assert.equal(result.match(/收回共享/g).length, 2);
  assert.doesNotMatch(result, /dap_a|group_a|dap_default|文档权限|模拟/);
  const unavailable = await render('Libraries', { ...example, directory_warning: '暂不可用' });
  assert.doesNotMatch(unavailable, /分配权限|修改|查个人权限/);
  assert.match(unavailable, /移除/);
  assert.match(unavailable, /收回共享/);
});

test('OJW stays read-only, empty DA spaces show creation guidance', async () => {
  const ojw = await render('Libraries', { ...example, spaces: [example.spaces[2]] });
  assert.match(ojw, /OJW 只读/);
  assert.doesNotMatch(ojw, /分配权限|查个人权限|移除|收回共享|共享策略|ojw_default/);
  const empty = await render('Libraries', { ...example, kbs: [] });
  assert.match(empty, /还没有知识库/);
  assert.doesNotMatch(empty, /分配权限/);
});

test('changing scope removes organization controls without losing scoped space settings', async () => {
  const tenant = { ...example, scope: 'tenant' };
  const space = { ...example, scope: 'space', spaces: example.spaces.slice(0, 1) };
  for (const view of [example, tenant, space]) assert.match(await render('Libraries', view), /收回共享/);
  assert.equal((await render('Roles')).match(/停用/g).length, 4);
  assert.equal((await render('Roles', tenant)).match(/停用/g).length, 1);
  assert.doesNotMatch(await render('Roles', space), /新建角色|停用|复制/);
  assert.doesNotMatch(await render('Policies.Groups', space), /新建授权组|管理成员|删除/);
  const settings = await render('Policies.Spaces', space);
  assert.match(settings, /查看知识库设置/);
  assert.doesNotMatch(settings, /新建空间/);
  assert.equal((await render('Administrators')).match(/设置管理员/g).length, 3);
  assert.equal((await render('Administrators', tenant)).match(/设置管理员/g).length, 2);
  assert.doesNotMatch(await render('Administrators', space), /设置管理员|组织知识管理员/);
  assert.equal((await render('Sharing', space)).match(/设置/g).length, 1);
});

test('audit shows human-readable scope, source, result and role version', async () => {
  const audit = await render('Activity', { ...example, events: [
    ...Array.from({ length: 120 }, () => ({ ...example.events[0], operation: 'session', summary: '轮询会话' })),
    ...example.events,
    { ...example.events[0], operation: 'management.revoke-share', source: 'owner', remove: true,
      summary: '共享人 employee_0001 · 评审组 · 阅览者 v1 · 收回阅读与检索' },
    { ...example.events[0], operation: 'management.reduction', source: 'owner',
      summary: '组织收紧共享 · 组织全员 · 下载者 v1 · 收回下载原件' },
  ] });
  assert.doesNotMatch(audit, /轮询会话/);
  assert.match(audit, /所有者共享/);
  assert.match(audit, /管理员收回共享/);
  assert.match(audit, /共享人 employee_0001 · 评审组/);
  assert.match(audit, /收回下载原件/);
  assert.match(audit, /管理员/);
  assert.match(audit, /默认空间 · 示例资料库 · employee_0002/);
  assert.match(audit, /分配 · 资料编辑 v1/);
  assert.match(audit, /成功/);
  assert.doesNotMatch(audit, /dap_a|dap_default|management\.assignment/);
});

test('duplicate role names retain scope, version and only the allowed role is shareable', async () => {
  const copy = { ...example.roles[3], name: '阅览者', version: 1, actions: ['upload'] };
  const data = {
    ...example,
    roles: [...example.roles.slice(0, 3), copy],
    assignments: [example.assignments[0], { ...example.assignments[2], role_name: copy.name, actions: copy.actions }],
    policies: [{ ...example.policies[0], role_ids: [copy.role_id] }],
  };
  const access = await render('Libraries', data);
  assert.match(access, /平台模板 · v1/);
  assert.match(access, /组织自定义 · v1/);
  assert.match(access, /所有者可共享上传资料/);
  assert.doesNotMatch(access, /所有者可共享阅读与检索/);
});

test('WeKnora libraries, backend labels, scopes and policy controls use the managed view', async () => {
  const space = { ...example.spaces[0], space_id: 'wk_default', name: '', backend_id: 'weknora' };
  const library = { ...example.kbs[0], backend_id: 'weknora', kb_id: 'wk_a', space_id: 'wk_default' };
  const data = {
    ...example, spaces: [space, ...example.spaces], kbs: [library, ...example.kbs],
    assignments: example.assignments.map((row) => ({ ...row, kb_id: 'wk_a' })),
  };
  const result = await render('Libraries', data);
  assert.match(result, /WeKnora 默认空间 · WeKnora/);
  assert.match(result, /查个人权限.*分配权限.*管理空间.*修改.*移除.*收回共享/);
  assert.match(await render('Administrators', data), /默认空间 · DA/);
  assert.match(await render('Policies.Spaces', data), /知识后端.*WeKnora.*DA/);
  assert.match(await render('Sharing', data), /适用于本组织的所有受管知识空间/);
});
