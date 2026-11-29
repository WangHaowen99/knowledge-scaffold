// 对象来源（schema 模式 / schema free 模式）第一批前端：新建向导请求体、项目设置的对象来源行、Studio 属性标签、
// 流程提示「还没有数据表」的多按钮与资料区的入口参数，以及 mock 的对象来源接口
import assert from 'node:assert/strict';
import test from 'node:test';
import * as F from '../src/api/mock/fixtures.js';
import { createBody, defaultPurpose, objectSourceApplies } from '../src/pages/create/createBody.js';
import { openIntent, withoutIntent } from '../src/pages/resources/resourcesModel.js';
import { schemaModeRow } from '../src/pages/settings/settingsModel.js';
import { fieldTag, fieldTags } from '../src/pages/studio/studioModel.js';
import { noticeView } from '../src/state/flow.js';

const base = {
  name: '甲', goal: '目标', files: [], industries: [], systems: [], caps: {}, engine: 'claude', buildMode: 'L2',
};

test('新建向导：起点是上传资料时带 schema_mode，示例、只选行业包时不带', () => {
  assert.equal(createBody({ ...base, starts: ['upload'], schemaMode: 'schema' }).schema_mode, 'schema');
  assert.equal(createBody({ ...base, starts: ['upload'], schemaMode: 'free' }).schema_mode, 'free');
  assert.equal(createBody({ ...base, starts: ['upload', 'industry_pack'], schemaMode: 'schema' }).schema_mode, 'schema');
  assert.equal('schema_mode' in createBody({ ...base, starts: ['industry_pack'], schemaMode: 'schema' }), false);
  assert.equal('schema_mode' in createBody({ ...base, starts: ['upload', 'example'], schemaMode: 'schema' }), false);
  assert.equal('schema_mode' in createBody({ ...base, starts: ['upload'] }), false);
  assert.equal(objectSourceApplies(['upload']), true);
  assert.equal(objectSourceApplies(['example']), false);
  assert.equal(objectSourceApplies(['upload', 'example']), false);
});

test('项目设置 · 对象来源：switchable_to 为 free 出「改为业务资料」要确认，为 schema 出「改为数据表」不确认，为 null 不出按钮', () => {
  assert.deepEqual(schemaModeRow({ mode: 'schema', explicit: true, switchable_to: 'free' }), {
    mode: 'schema', value: '数据表', action: { to: 'free', label: '改为业务资料', confirm: '改后不能改回' },
  });
  assert.deepEqual(schemaModeRow({ mode: 'free', explicit: true, switchable_to: 'schema' }), {
    mode: 'free', value: '业务资料', action: { to: 'schema', label: '改为数据表', confirm: null },
  });
  assert.deepEqual(schemaModeRow({ mode: 'free', explicit: true, switchable_to: null }), { mode: 'free', value: '业务资料', action: null });
  // 接口没回：用项目元数据；都没有（旧项目）按业务资料，不出按钮
  assert.deepEqual(schemaModeRow(null, { schema_mode: 'schema' }), { mode: 'schema', value: '数据表', action: null });
  assert.deepEqual(schemaModeRow(null, {}), { mode: 'free', value: '业务资料', action: null });
  // 改到自己、不认识的方向都不出按钮
  assert.equal(schemaModeRow({ mode: 'free', switchable_to: 'free' }).action, null);
  assert.equal(schemaModeRow({ mode: 'free', switchable_to: 'other' }).action, null);
});

test('Studio 属性标签：属性规则含「派生：」「派生:」是派生，含「非库字段」是非库字段，其余没有', () => {
  assert.equal(fieldTag('单位：件；派生：由 [[安全库存测算]] 写入'), '派生');
  assert.equal(fieldTag('派生:由 [[测算]] 写入'), '派生');
  assert.equal(fieldTag('非库字段；取自制度文档'), '非库字段');
  assert.equal(fieldTag('必填'), null);
  assert.equal(fieldTag('派生属性另见说明'), null);
  assert.equal(fieldTag(''), null);
  assert.equal(fieldTag(undefined), null);
});

test('Studio 属性标签：从「对象属性清单」表按英文名称取，没写英文名称用中文名称，没有属性规则列的表不认', () => {
  const entry = {
    sections: [
      { level: 1, title: '对象描述', content_md: '某一日门店的库存快照。' },
      {
        level: 1,
        title: '对象属性清单',
        content_md: [
          '| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |',
          '|--------|--------|-----|----|-----|--------|--------|',
          '| 门店编码 | store_code | 门店 | 是 | 字符串 | 店号 | 必填 |',
          '| 日均销量 | avg_daily_sales | 平均销量 | 否 | 小数 | 日均 | 单位：件/日；派生：由 [[安全库存测算]] 写入 |',
          '| 计量单位 | unit | 单位 | 否 | 枚举 | 单位 | 非库字段；取值：件 |',
          '| 备注说明 |  | 备注 | 否 | 文本 | 无 | 非库字段 |',
        ].join('\n'),
      },
      { level: 1, title: '其他表', content_md: '| 英文名称 | 说明 |\n|---|---|\n| x | 派生：由 [[甲]] 写入 |' },
    ],
  };
  assert.deepEqual(fieldTags(entry), { avg_daily_sales: '派生', unit: '非库字段', 备注说明: '非库字段' });
  assert.deepEqual(fieldTags({ sections: [] }), {});
  assert.deepEqual(fieldTags(null), {});
});

test('流程提示：schema_tables_missing 出文字和两个按钮，上传预设用途为数据 Schema；只有 action 的旧提示照旧不画', () => {
  const view = noticeView(F.schemaTablesMissingNotice());
  assert.equal(view.text, '还没有数据表');
  assert.deepEqual(view.buttons.map((b) => [b.label, b.icon, b.action.page, b.query]), [
    ['上传数据表', 'upload', 'resources', { open: 'upload', purpose: 'schema' }],
    ['接入数据源', 'db', 'resources', { open: 'datasource' }],
  ]);
  assert.equal(noticeView({ kind: 'changeset_conflict', count: 1, text: '这一轮和你的修改有冲突', action: { type: 'navigate', page: 'inbox' } }), null);
  assert.equal(noticeView({ kind: 'assembly_pending', text: '插件变更下一条消息生效', action: { type: 'navigate', page: 'proj-settings' }, actions: [] }), null);
  // 不是跳页的按钮没有地址参数，交给建议条同一套动作处理
  const send = noticeView({ kind: 'x', text: 't', actions: [{ label: '重试', type: 'retry' }] });
  assert.equal(send.buttons[0].query, null);
  // 别的提示带 open 照传，不预设用途
  assert.deepEqual(noticeView({ kind: 'x', text: 't', actions: [{ label: '上传', type: 'navigate', page: 'resources', open: 'upload', params: { a: '1' } }] }).buttons[0].query, { a: '1', open: 'upload' });
});

test('资料区入口参数：open=upload|datasource，上传可带已知用途；做完去掉 open 与 purpose', () => {
  assert.deepEqual(openIntent({ open: 'upload', purpose: 'schema' }), { open: 'upload', purpose: 'schema' });
  assert.deepEqual(openIntent({ open: 'upload', purpose: 'nope' }), { open: 'upload', purpose: null });
  assert.deepEqual(openIntent({ open: 'datasource', purpose: 'schema' }), { open: 'datasource', purpose: null });
  assert.equal(openIntent({ open: 'other' }), null);
  assert.equal(openIntent({}), null);
  assert.deepEqual(withoutIntent({ open: 'upload', purpose: 'schema', path: 'resource/a.xlsx' }), { path: 'resource/a.xlsx' });
});

test('mock：新建带 schema_mode、对象来源只能从数据表改成业务资料，反方向 409', async () => {
  globalThis.window = { location: { search: '' }, localStorage: { getItem: () => null } };
  const { createMockServer } = await import('../src/api/mock/index.js');
  const mock = createMockServer();
  delete globalThis.window;
  const call = (method, path, body) => mock.fetch(`/api/v1${path}`, {
    method, headers: { Authorization: 'Bearer mock.zhangsan.1' }, body: body ? JSON.stringify(body) : undefined,
  });
  const created = await (await call('POST', '/projects', { name: '对象来源测试', goal: 'g', schema_mode: 'schema' })).json();
  assert.equal(created.schema_mode, 'schema');
  const P = `/projects/${created.id}/schema-mode`;
  assert.deepEqual(await (await call('GET', P)).json(), { mode: 'schema', explicit: true, switchable_to: 'free' });
  assert.deepEqual(await (await call('PUT', P, { mode: 'free' })).json(), { mode: 'free', explicit: true, switchable_to: null });
  const back = await call('PUT', P, { mode: 'schema' });
  assert.equal(back.status, 409);
  assert.equal((await back.json()).code, 'schema_mode_irreversible');
});

test('对象来源选数据表：没手动指定用途的表格文件按数据表上传', () => {
  const base = { name: '项目', goal: '目标', industries: [], systems: [], caps: {}, engine: 'claude', buildMode: 'L2' };
  const files = [
    { name: '订单.xlsx', purpose: 'auto', upload: { upload_id: 'u1' } },
    { name: '制度.pdf', purpose: 'auto', upload: { upload_id: 'u2' } },
    { name: '术语.csv', purpose: 'term', upload: { upload_id: 'u3' } },
  ];
  const purposes = (s) => createBody({ ...base, files, ...s }).materials.map((m) => m.purpose);
  assert.deepEqual(purposes({ starts: ['upload'], schemaMode: 'schema' }), ['schema', 'auto', 'term']);
  assert.deepEqual(purposes({ starts: ['upload'], schemaMode: 'free' }), ['auto', 'auto', 'term']);
  assert.deepEqual(purposes({ starts: ['upload', 'example'], schemaMode: 'schema' }), ['auto', 'auto', 'term']);
  assert.equal(defaultPurpose('a.XLSM', 'schema'), 'schema');
  assert.equal(defaultPurpose('a.md', 'schema'), 'auto');
});
