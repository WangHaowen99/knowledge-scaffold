import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  canonicalizeSqlTableIdentifiers,
  createNl2SqlServer,
  prepareNl2SqlSelect,
} from '../src/server.js';

test('结构发现只读取授权场景的元数据', async () => {
  const tables = [{name: 'orders', columns: [{name: 'amount', type: 'decimal'}]}];
  const server = createNl2SqlServer({
    defaultScene: 'demo',
    async readSchema(scene) { assert.equal(scene, 'orders_demo'); return tables; },
    async generateSql() { throw new Error('unexpected generation'); },
    async runSelect() { throw new Error('unexpected query'); },
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    const address = server.address();
    assert.ok(address && typeof address === 'object');
    const post = (scene: string) => fetch(`http://127.0.0.1:${address.port}/api/v1/schema`, {
      method: 'POST', body: JSON.stringify({scene}),
    });
    assert.equal((await post('')).status, 422);
    assert.deepEqual(await (await post('orders_demo')).json(), {tables});
    tables[0].columns = Array(257).fill(tables[0].columns[0]);
    assert.equal((await post('orders_demo')).status, 413);
  } finally {
    server.close();
  }
});

test('NL2SQL 按真实 schema 纠正模型生成的表名大小写', () => {
  const tables = ['WarehouseZone', 'PickTask', 'Product'];
  assert.equal(
    canonicalizeSqlTableIdentifiers(
      'SELECT z.Capacity_UnitsPerDay FROM warehousezone z JOIN `pIcktask` t ON t.ZoneID = z.WarehouseZoneID',
      tables,
    ),
    'SELECT z.Capacity_UnitsPerDay FROM `WarehouseZone` z JOIN `PickTask` t ON t.ZoneID = z.WarehouseZoneID',
  );
  assert.equal(
    canonicalizeSqlTableIdentifiers(
      'SELECT * FROM demo_scene.product',
      tables,
    ),
    'SELECT * FROM demo_scene.`Product`',
  );
});

test('NL2SQL 连接探测允许 Scene 数据库尚无数据表', async () => {
  let schemaReadCount = 0;
  const loadEmptySchema = async () => {
    schemaReadCount += 1;
    throw new Error('scene（数据库）不存在或为空：mv_shadow_project');
  };
  const sql = await prepareNl2SqlSelect('SELECT 1 AS ok', loadEmptySchema);

  assert.equal(sql, 'SELECT 1 AS ok LIMIT 200');
  assert.equal(schemaReadCount, 0);
  await assert.rejects(
    prepareNl2SqlSelect('SELECT * FROM orders', loadEmptySchema),
    /scene（数据库）不存在或为空/,
  );
  assert.equal(schemaReadCount, 1);
});

test('NL2SQL provider 服务提供鉴权查询和 Consumer 兼容结果', async () => {
  const calls: { question?: string; scene?: string; sql?: string } = {};
  const server = createNl2SqlServer({
    token: 'provider-token',
    defaultScene: 'default_scene',
    async generateSql(question, scene) {
      calls.question = question; calls.scene = scene;
      return 'SELECT location_id FROM warehouse_location';
    },
    async runSelect(sql, scene) {
      calls.sql = sql; calls.scene = scene;
      return { rows: [{ yard_id: 'Y01' }], sql: `${sql} LIMIT 200` };
    },
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const address = server.address();
  assert.ok(address && typeof address === 'object');
  const base = `http://127.0.0.1:${address.port}`;

  try {
    assert.equal((await fetch(`${base}/health`)).status, 200);
    assert.equal((await fetch(`${base}/api/v1/query`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: '查询仓储位置' }),
    })).status, 401);

    const response = await fetch(`${base}/api/v1/query`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer provider-token' },
      body: JSON.stringify({ question: '查询仓储位置', scene: 'mw_proj_demo' }),
    });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), {
      success: true,
      data: [{ yard_id: 'Y01' }],
      row_count: 1,
      sql: 'SELECT location_id FROM warehouse_location LIMIT 200',
    });
    assert.deepEqual(calls, {
      question: '查询仓储位置',
      scene: 'mw_proj_demo',
      sql: 'SELECT location_id FROM warehouse_location',
    });
  } finally {
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});

test('NL2SQL 拒绝读写服务器文件和访问系统库的查询', async () => {
  let schemaReadCount = 0;
  const loadTables = async () => {
    schemaReadCount += 1;
    return ['orders'];
  };
  for (const [sql, reason] of [
    ["SELECT LOAD_FILE('/etc/hostname')", /不能读写服务器文件/],
    ["SELECT id FROM orders LIMIT 1 INTO OUTFILE '/tmp/orders.csv'", /不能读写服务器文件/],
    ["SELECT id FROM orders INTO DUMPFILE '/tmp/orders.bin'", /不能读写服务器文件/],
    ['SELECT user, authentication_string FROM mysql.user', /不能访问系统库/],
    ['SELECT * FROM `performance_schema`.threads', /不能访问系统库/],
    ['SELECT table_name FROM information_schema.tables', /不能访问系统库/],
    ['SELECT * FROM orders o JOIN sys . version v ON 1 = 1', /不能访问系统库/],
  ] as const) {
    await assert.rejects(prepareNl2SqlSelect(sql, loadTables), reason, sql);
  }
  assert.equal(schemaReadCount, 0);

  // 名字里只是含有系统库字样的业务字段不受影响
  assert.equal(
    await prepareNl2SqlSelect('SELECT o.sys_flag, o.mysql_version FROM orders o', loadTables),
    'SELECT o.sys_flag, o.mysql_version FROM `orders` o LIMIT 200',
  );
});

test('NL2SQL 拒绝把系统库当作 scene', async () => {
  const scenes: string[] = [];
  const server = createNl2SqlServer({
    defaultScene: 'default_scene',
    async generateSql() {
      return 'SELECT 1';
    },
    async runSelect(sql, scene) {
      scenes.push(scene);
      return { rows: [], sql };
    },
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const address = server.address();
  assert.ok(address && typeof address === 'object');

  try {
    for (const scene of ['mysql', 'PERFORMANCE_SCHEMA', 'sys', 'information_schema']) {
      const response = await fetch(`http://127.0.0.1:${address.port}/api/v1/sql`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sql: 'SELECT 1', scene }),
      });
      assert.deepEqual(await response.json(), { success: false, error: `scene 非法：${scene}` });
    }
    assert.deepEqual(scenes, []);
  } finally {
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});
