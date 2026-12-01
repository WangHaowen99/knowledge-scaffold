// The ?mock=1 backend answers the contracts' paths and shapes; these tests pin the
// rules it demonstrates (补空不改版，改动出修订版) and the client calls on top of it.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Api } from '../src/api/client.ts';
import { ApiError } from '../src/api/transport.ts';
import { MockBackend } from '../src/mock/server.ts';

const PID = 'pkg_hs0000000001';

function setup() {
  const mock = new MockBackend();
  mock.latency = 0;
  const queue: (() => void)[] = [];
  mock.data.timer = (fn) => {
    queue.push(fn);
  };
  const flush = () => {
    while (queue.length) (queue.shift() as () => void)();
  };
  return { mock, api: new Api(mock), flush };
}

test('package list, versions and overview in the contract shapes', async () => {
  const { api } = setup();
  const pkgs = await api.packages();
  assert.equal(pkgs[0].id, PID);
  assert.deepEqual(pkgs.map((p) => p.status), ['published', 'building', 'published', 'draft']);
  const vers = await api.versions(PID);
  assert.deepEqual(vers.map((v) => [v.version, v.is_current]), [['1.3.0', true], ['1.2.0', false], ['1.1.0', false]]);
  const ov = await api.overview(PID, '1.3.0');
  assert.deepEqual(ov.health.provenance, { with: 50, total: 55 });
  assert.deepEqual(ov.todos.map((t) => [t.kind, t.count]), [['no_provenance', 5], ['unmapped_objects', 3], ['pending_mappings', 2]]);
});

test('paths outside the contracts are refused', async () => {
  const { mock } = setup();
  const r = await mock.request({ service: 'hub', method: 'GET', path: '/v1/secrets' });
  assert.equal(r.status, 403);
});

test('confirming and filling gaps change the current set; changing a value goes to the draft', async () => {
  const { api } = setup();
  let m = await api.mapping(PID, '1.3.0');
  const rev = m.rev;
  let r = await api.patchMapping(PID, '1.3.0', rev, [{ op: 'confirm', object: '补水泵', attribute: '额定流量' }]);
  assert.deepEqual(r.applied, [{ op: 'confirm', to: 'current' }]);
  assert.equal(r.draft, null);
  r = await api.patchMapping(PID, '1.3.0', r.rev, [{ op: 'set_join', object: '补水泵', table: 'makeup_flow', join: { from: ['pump_spec.pump_id'], to: ['makeup_flow.pump_no'] } }]);
  assert.deepEqual(r.applied, [{ op: 'set_join', to: 'draft' }]);
  assert.equal(r.draft?.edits, 1);
  m = await api.mapping(PID, '1.3.0');
  const join = m.objects[0].tables[2];
  assert.equal(join.draft, true);
  assert.equal(join.join?.status, 'manual');
  await assert.rejects(api.patchMapping(PID, '1.3.0', rev, [{ op: 'confirm', object: '补水泵', attribute: '型号' }]), (e: ApiError) => e.code === 'conflict');
});

test('publishing the draft registers revision 1.3.1 and makes it current', async () => {
  const { api } = setup();
  const m = await api.mapping(PID, '1.3.0');
  await api.patchMapping(PID, '1.3.0', m.rev, [{ op: 'set_join', object: '补水泵', table: 'makeup_flow', join: { from: ['pump_spec.pump_id'], to: ['makeup_flow.pump_no'] } }]);
  const p = await api.publishDraft(PID);
  assert.equal(p.version, '1.3.1');
  const vers = await api.versions(PID);
  assert.deepEqual(vers.slice(0, 2).map((v) => [v.version, v.kind, v.is_current]), [['1.3.1', 'revision', true], ['1.3.0', 'release', false]]);
  assert.equal((await api.mapping(PID, '1.3.1')).draft, null);
});

test('trial query: joining on 站号 fans out, joining on 泵编号 gives one row per pump', async () => {
  const { api } = setup();
  let t = await api.testMapping(PID, '1.3.0', { object: '补水泵', use_draft: true });
  assert.equal(t.results[0].row_count, 9);
  assert.equal(t.results[0].problems?.[0]?.kind, 'fanout');
  const m = await api.mapping(PID, '1.3.0');
  await api.patchMapping(PID, '1.3.0', m.rev, [{ op: 'set_join', object: '补水泵', table: 'makeup_flow', join: { from: ['pump_spec.pump_id'], to: ['makeup_flow.pump_no'] } }]);
  t = await api.testMapping(PID, '1.3.0', { object: '补水泵', use_draft: true });
  assert.equal(t.results[0].row_count, 3);
  assert.equal(t.results[0].ok, true);
});

test('AI auto-configuration streams five steps and configures the remaining objects', async () => {
  const { api, flush } = setup();
  const { job_id } = await api.autoMap(PID, '1.3.0', {});
  const events: string[] = [];
  let ended = false;
  api.jobEvents(job_id, { event: (_s, e, d) => events.push(e === 'step' ? `${(d as { id: string; state: string }).id}:${(d as { state: string }).state}` : e), end: () => (ended = true) });
  flush();
  await new Promise((r) => setTimeout(r, 5));
  assert.equal(events.filter((e) => e.endsWith(':done')).length, 5);
  assert.equal(events.at(-1), 'finished');
  assert.equal(ended, true);
  const m = await api.mapping(PID, '1.3.0');
  assert.equal(m.summary.objects.configured, 6);
  assert.deepEqual(m.summary.attributes, { mapped: 17, total: 18 });
});

test('connector AI fill never fills the password; test needs it; RSI is prepared then started', async () => {
  const { api } = setup();
  const types = await api.connectorTypes();
  assert.deepEqual(types.map((t) => t.type), ['postgresql', 'mysql', 'sqlserver', 'neo4j']);
  const fill = await api.autofill({ text: '图库在 Neo4j，地址 graph.example.com:7687，库 pipenet，只读账号 reader。', attachment: { name: 'a.cypher', content: '' } });
  assert.equal(fill.type, 'neo4j');
  assert.deepEqual(fill.config, { uri: 'bolt://graph.example.com:7687', database: 'pipenet', username: 'reader', readonly: true });
  assert.equal(fill.log.at(-1)?.status, 'warn');
  assert.equal((await api.testConnector({ type: 'neo4j', config: fill.config })).ok, false);
  assert.equal((await api.testConnector({ type: 'neo4j', config: fill.config, secrets: { password: `pw-${Date.now()}` } })).ok, true);
  const prep = await api.optimize(PID, '1.3.0', 'ev_hs_130');
  assert.ok(prep.routed.modeling > 0);
  assert.ok(prep.rsi);
  assert.equal(prep.rsi.package.version, '1.3.0');
  const started = await api.rsiStart(prep.rsi);
  assert.ok(started.task_id);
  const records = await api.optimizations(PID, '1.3.0');
  assert.equal(records[0]?.rsi?.task_id, started.task_id);
  assert.equal((await api.rsiStatus(started.task_id)).state, 'completed');
  await api.rsiAdopt(started.task_id, PID);
  assert.equal((await api.optimizations(PID, '1.3.0'))[0]?.rsi?.adopted, true);
});

test('settings take an imported question set; deleting a locked package is refused', async () => {
  const { api } = setup();
  const s = await api.settings(PID);
  const next = await api.putSettings(PID, { ...s, eval: { ...s.eval, set: { cases: [{ question: '甲' }, { question: '乙' }] } } });
  assert.equal(next.eval.cases, 2);
  await assert.rejects(api.deletePackage(PID), (e: ApiError) => e.code === 'conflict' && (e.detail as { locked_sessions: number }).locked_sessions === 1);
});
