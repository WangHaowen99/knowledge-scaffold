import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  needsScope, mappingColumns, mappingColumnEdits, mappingDiffRows, validSourceField, columnDetails,
  availableColumns, connectionTypes, directProviders, isSearchSource, sourceSummary, workspaceSelection,
  requiresSourcePreview,
  requiresLocalMapping,
  runMappingInfo,
  scopeErrors,
  graphScopeProblem,
  scopeOf,
  parseRoute,
  mappingReleaseRow,
  draftProgress, publicationLabel, trialDeadline, unchangedCopy,
  parseCases,
  caseState,
  canResume,
  runDeletionMessage,
  datasetIssue,
  datasetFieldErrors,
  emptySource,
  sourceFromRecord,
  sourcePayload,
  packageIds,
  runStartTime,
  mappingVerificationRuns,
  judgeMissingReason,
  modelingProjectQueries,
  modelingProjectLabel,
  DEFAULT_CONCURRENCY,
  MAX_CONCURRENCY,
  modelOptionLabel,
  modelOptionGroups,
  packageVersions,
  taskRows,
  artifactState,
  notificationState,
  optimizationState,
  handledText,
  feedbackStatus,
  resultCounts,
  mainScoreText,
  scoreText,
  passRate,
  sourceWorkspace,
  duration,
  carriedState,
  carryoverCounts,
  ASSERTION_TITLES,
  evidenceText,
  hasGoldenCases,
  solverContract,
  solverNeedsGraph,
} from '../src/domain.js';

test('版本对比忽略属性顺序和未变化的值，逐行对齐原值和新值', () => {
  const before = { readable: true, required: false, source: 'sample', type: 'string' };
  const after = { source: 'sample_new', type: 'string', required: false, readable: true };
  const changed = { label: '数据源字段', before: 'sample', after: 'sample_new' };
  assert.deepEqual(mappingDiffRows({ kind: 'field', before, after }), [changed]);
  assert.deepEqual(mappingDiffRows({ kind: 'field', before, after: { ...after, required: true, readable: false } }), [
    changed, { label: '必填', before: false, after: true }, { label: '可读取', before: true, after: false },
  ]);
});

test('版本对比保留新增、移除、主键及嵌套参数的语义', () => {
  const field = { type: 'string', source: 'sample' };
  assert.deepEqual(mappingDiffRows({ kind: 'field', before: null, after: field }), [
    { label: '数据源字段', before: '未映射', after: 'sample' }, { label: '类型', before: undefined, after: 'string' },
  ]);
  assert.equal(mappingDiffRows({ kind: 'field', before: field, after: null })[0].after, '未映射');
  assert.equal(mappingDiffRows({ kind: 'added' })[0].after, '已添加');
  assert.equal(mappingDiffRows({ kind: 'removed' })[0].after, '已移除');
  assert.deepEqual(mappingDiffRows({ kind: 'primary_key', before: ['first'], after: ['second'] }),
    [{ label: '', before: ['first'], after: ['second'] }]);
  assert.deepEqual(mappingDiffRows({ kind: 'operation', before: { parameters: [{ field: 'size', value: 0 }] },
    after: { parameters: [{ value: 1, field: 'size' }] } }), [{ label: '参数 [1] / value', before: 0, after: 1 }]);
});

test('结构编辑保留未匹配、手填和排除字段，只提交改动的目标列', () => {
  const draft = { definitions: { Order: { fields: { id: { stored: true }, amount: { stored: true }, note: { stored: true } } } },
    mapping: { objects: { Order: { resource: 'orders', fields: { id: { source: 'order_id' } } } } },
    effective_edits: [{ op: 'exclude_field', object: 'Order', field: 'note' }] };
  const input = mappingColumns(draft);
  assert.deepEqual(input.Order.fields, { id: 'order_id', amount: '', note: null });
  assert.deepEqual(mappingColumnEdits(draft, input), []);
  input.Order.fields.amount = 'total';
  assert.deepEqual(mappingColumnEdits(draft, input), [{ op: 'set_column', object: 'Order', field: 'amount', table: 'orders', column: 'total' }]);
  assert.throws(() => mappingColumnEdits(draft, {}));
  input.Order.resource = 'other';
  assert.throws(() => mappingColumnEdits(draft, input));
  input.Order.resource = 'orders'; delete input.Order.fields.id;
  assert.throws(() => mappingColumnEdits(draft, input));
});

test('手填数据源字段与结构编辑使用相同规则，图导入修改输入表而非节点标签', () => {
  for (const value of ['new_field', ' 字段2 ', '_key', 'a'.repeat(64)]) assert.ok(validSourceField(value));
  for (const value of [null, ' ', '1name', 'name.value', 'a'.repeat(65)]) assert.equal(validSourceField(value), false);
  const draft = { graph_import: true, definitions: { Item: { fields: { key: { stored: true } } } }, effective_edits: [],
    mapping: { objects: { Item: { resource: 'Item', sources: [{ resource: 'rows' }], fields: { key: { source: 'key', source_column: 'old' } } } } } };
  const input = mappingColumns(draft);
  input.Item.fields.key = 'new_key';
  assert.deepEqual(mappingColumnEdits(draft, input), [{ op: 'set_column', object: 'Item', field: 'key', table: 'rows', column: 'new_key' }]);
  input.Item.fields.key = 'not valid';
  assert.throws(() => mappingColumnEdits(draft, input), /数据源字段名/);
});

test('the external connection chooser distinguishes direct and workspace support', () => {
  assert.deepEqual(directProviders, Object.keys(connectionTypes));
  assert.equal(Object.keys(connectionTypes).length, 8);
  assert.deepEqual(Object.values(connectionTypes), ['NL2SQL HTTP', 'NL2SQL Template', 'Neo4J 图查询', '第三方数据 API Gateway', 'PostgreSQL 查询', 'HugeGraph 图查询', 'MindsDB', 'DataAgent']);
  for (const [provider, name] of Object.entries(connectionTypes)) {
    const summary = sourceSummary({ mode: 'workspace', provider, workspace_ref: { purpose: 'business', source_revision: 2 } });
    assert.ok(summary.includes(name));
    assert.match(summary, /工作空间连接.*业务数据源/);
    assert.doesNotMatch(summary, /QA|r2|api_gateway/);
  }
  assert.match(sourceSummary({ mode: 'workspace', provider: 'postgres', workspace_ref: { purpose: 'search' } }), /PostgreSQL.*知识检索数据源/);
});

test('问答评测按用途区分工作空间和独立连接，不按提供方推断', () => {
  for (const provider of directProviders) {
    assert.equal(isSearchSource({ provider, purpose: 'business' }), false);
    assert.equal(isSearchSource({ provider, purpose: 'search' }), true);
    assert.equal(isSearchSource({ provider, workspace_ref: { purpose: 'search' } }), true);
  }
  assert.equal(isSearchSource({ mode: 'dataset' }), false);
  assert.equal(canResume({ status: 'interrupted', execution_kind: 'mcp' }), false);
});

test('only a single matching workspace connection can be saved; stale references require confirmation', () => {
  const ref = { workspace_id: 'demo', ontology_id: 'example' };
  const target = { provider_id: 'api_gateway', purpose: 'business', target_ref: 'target', source_revision: 3 };
  const selected = workspaceSelection(ref, [target], 'api_gateway');
  assert.deepEqual(selected, { ...ref, purpose: 'business', target_ref: 'target', source_revision: 3 });
  assert.deepEqual(workspaceSelection(ref, [target], ''), selected);
  assert.equal(workspaceSelection(ref, [target], 'postgres'), null);
  assert.equal(workspaceSelection(selected, [{ ...target, target_ref: 'new' }]), null);
  for (const items of [undefined, [], [target, target]]) assert.equal(workspaceSelection(ref, items), null);
  assert.deepEqual(sourcePayload({ ...emptySource(), name: 'Example', mode: 'workspace', workspace_ref: selected }),
    { name: 'Example', mode: 'workspace', workspace_ref: selected });
});

test('suggestions omit fields already taken by a mapping or graph import', () => {
  assert.deepEqual(availableColumns(['id', 'label', 'title'], { id: { source: 'id' }, display: { source_column: 'label', source: 'display' } }), ['title']);
});

test('mapping verification offers only completed, passing tasks for this release, source revision and mapping', () => {
  const source = { id: 'source', revision: 3 };
  const version = { mapping_id: 'active', base_release_id: 'v1', effective_digest: 'same' };
  const inputs = { data_source_id: source.id, data_source_revision: source.revision };
  const task = { status: 'completed', summary: { strict_pass_rate: 1, inputs }, package_ref: { release_id: 'v1' },
    mapping_snapshot: { mapping_id: 'active' } };
  const draft = { ...task, mapping_snapshot: { draft_id: 'prior', effective_digest: 'same' } };
  const tasks = [task, draft, { ...task, status: 'running' }, { ...task, package_ref: { release_id: 'v2' } },
    { ...task, summary: { strict_pass_rate: 0.5, inputs } },
    { ...task, summary: { strict_pass_rate: 1, inputs: { ...inputs, data_source_revision: 2 } } },
    { ...task, summary: { strict_pass_rate: 1, inputs: { ...inputs, data_source_id: 'other' } } },
    { ...task, mapping_snapshot: { mapping_id: 'other', effective_digest: 'same' } },
    { ...task, mapping_snapshot: { draft_id: 'prior', effective_digest: 'different' } },
    { ...task, mapping_snapshot: null }];
  assert.deepEqual(mappingVerificationRuns(tasks, version, source), [task, draft]);
});

test('deletion confirmation matches what the task owns', () => {
  const run = { id: 'a'.repeat(32), workspace: 'workspace_demo', managed_workspace: false };
  assert.match(runDeletionMessage(run), /知识包和数据源配置会保留/);
  assert.doesNotMatch(runDeletionMessage(run), /一并删除/);
  assert.match(runDeletionMessage({ ...run, managed_workspace: true }), /临时工作空间及其中的内容会一并删除/);
  assert.doesNotMatch(runDeletionMessage({ id: run.id }), /临时工作空间|所绑定的工作空间/);
  assert.match(runDeletionMessage({ ...run, summary: { inputs: { temporary_sql_dataset: true } } }), /临时 SQL 数据会一并清理/);
});

test('database form validates test and save fields and preserves a saved password', () => {
  const form = { host: 'mysql.example.net', port: 3306, user: '', password: '', query_url: '' };
  assert.deepEqual(Object.keys(datasetFieldErrors(form)), ['user', 'password']);
  const saved = { ...form, user: 'synthetic_user', password_set: true };
  assert.deepEqual(datasetFieldErrors({ ...form, user: saved.user }, saved), {});
  assert.ok(datasetFieldErrors({ ...form, user: saved.user, host: 'other.example.net' }, saved).password);
  assert.ok(datasetFieldErrors({ ...form, port: 0 }).port);
  assert.ok(datasetFieldErrors({ ...form, query_url: 'sftp://example.net' }).query_url);
  assert.equal(datasetFieldErrors({ ...form, query_url: 'https://example.net/query-adapter' }).query_url, undefined);
  assert.ok(datasetFieldErrors({ ...form, query_url: 'https://example.net:0' }).query_url);
});

test('upload storage errors explain saved files and how to resume old interrupted tasks', () => {
  const run = { status: 'interrupted', error: { code: 'dataset_unconfigured', message: 'legacy message' } };
  assert.match(datasetIssue(run).message, /文件已保存/);
  assert.match(datasetIssue(run).message, /上传数据存储设置/);
  assert.ok(canResume(run));
  assert.equal(datasetIssue({ error: { code: 'graph_key_missing' } }), null);
  assert.equal(datasetIssue({ error: { code: 'dataset_import_failed', message: 'Synthetic connection failure' } }).message,
    'Synthetic connection failure');
});

// Package identifiers and project names are synthetic.
test('modeling project lookup asks once per package in bounded batches', () => {
  const runs = [
    { package_ref: { ontology_id: 'package_b' } },
    { package_ref: { ontology_id: 'package_a' } },
    { package_ref: { ontology_id: 'package_b' } },
    { package_ref: {} },
  ];
  assert.deepEqual(packageIds(runs), ['package_a', 'package_b']);
  const ids = Array.from({ length: 21 }, (_, i) => `package_${i}`);
  const queries = modelingProjectQueries(ids);
  assert.equal(queries.length, 2);
  assert.equal(queries[0].split('&').length, 20);
  assert.equal(queries[1], 'ontology_id=package_20');
});

test('modeling project label shows one name and the total count', () => {
  assert.equal(modelingProjectLabel(undefined), '—');
  assert.equal(modelingProjectLabel({ projects: [], total: 0 }), '—');
  assert.equal(modelingProjectLabel({ projects: ['project_alpha'], total: 1 }), 'project_alpha');
  assert.equal(modelingProjectLabel({ projects: ['project_alpha', 'project_beta'], total: 7 }), 'project_alpha 等 7 个');
});

test('old package bookmarks and Mapping links open the same library', () => {
  assert.deepEqual(parseRoute('#/packages'), { page: 'mappings' });
  assert.deepEqual(parseRoute('#/mappings'), { page: 'mappings' });
});

test('column details omit missing metadata and separators', () => {
  assert.equal(columnDetails(), '');
  assert.equal(columnDetails('  ', '—'), '');
  assert.equal(columnDetails('decimal', null), 'decimal');
  assert.equal(columnDetails(undefined, ' 金额 '), '金额');
  assert.equal(columnDetails('decimal', '金额'), 'decimal · 金额');
});

test('Mapping release filter keeps matching drafts and older publications without mixing releases', () => {
  const family = { id: 'demo', package_ref: { release_id: 'next' } };
  const versions = ['next', 'old', 'removed'].map((base_release_id) => ({ family_id: family.id, base_release_id,
    status: base_release_id === 'removed' ? 'withdrawn' : 'verified' }));
  const draft = { family_id: family.id, package_ref: { release_id: 'draft-only' } };
  const filter = (release) => mappingReleaseRow(family, versions, [draft, { ...draft, family_id: 'other' }], release);
  assert.deepEqual(filter('old'), { family, latest: versions[1], pending: [], releaseId: 'old' });
  assert.deepEqual(filter('draft-only'), { family, latest: undefined, pending: [draft], releaseId: 'draft-only' });
  assert.equal(filter('removed'), null);
  assert.deepEqual(filter(''), { family, latest: versions[0], pending: [draft], releaseId: 'next' });
});

test('only untouched copies of the latest release present as plain edit', () => {
  const version = { mapping_id: 'published', effective_digest: 'same', base_release_id: 'base' };
  const draft = { revision: 1, parent_mapping_id: 'published', effective_digest: 'same', package_ref: { release_id: 'base' },
    data_source_revision: 1, checks: { trial: { state: 'pending' } } };
  assert.equal(unchangedCopy(draft, version, { revision: 1 }), true);
  for (const delta of [{ revision: 2 }, { parent_mapping_id: 'other' }, { effective_digest: 'changed' },
    { package_ref: { release_id: 'other' } }, { data_source_revision: 2 }, { checks: { trial: { state: 'passed' } } }]) {
    assert.equal(unchangedCopy({ ...draft, ...delta }, version, { revision: 1 }), false);
  }
});

test('draft progress reflects trial evidence, never a reserved publication number', () => {
  assert.equal(draftProgress({ state: 'pending' }).label, '待试查');
  assert.equal(draftProgress({ state: 'pending', check_id: 'trial' }).polling, true);
  assert.equal(draftProgress({ state: 'checking' }).label, '试查中');
  assert.equal(draftProgress({ state: 'stale' }).label, '需重新试查');
  assert.equal(draftProgress({ state: 'failed' }).label, '试查失败');
  assert.equal(draftProgress({ state: 'cancelled' }).label, '试查已取消');
  const trial = { state: 'passed', checked_at: 1000 };
  assert.equal(trialDeadline(trial), 1600000);
  assert.equal(draftProgress(trial, 1599999).label, '待发布');
  assert.equal(draftProgress(trial, 1600000).label, '需重新试查');
  assert.equal(draftProgress({ state: 'passed' }).label, '需重新试查');
});

test('only a new publication supersedes the previous version, withdrawal restores it', () => {
  const family = { id: 'example', package_ref: { release_id: 'base' } };
  const draft = { family_id: family.id, package_ref: { release_id: 'next' } };
  const first = { family_id: family.id, status: 'tested', version_label: 'V1.0', base_release_id: 'base' };
  const second = { ...first, status: 'verified', version_label: 'V1.1', base_release_id: 'next' };
  assert.equal(mappingReleaseRow(family, [], [draft]).releaseId, 'next');
  assert.equal(mappingReleaseRow(family, [first], [draft]).latest, first);
  assert.equal(mappingReleaseRow(family, [second, first], []).latest, second);
  assert.equal(publicationLabel(first), '已发布');
  assert.equal(publicationLabel(second), '已发布 · 评测已验证');
  const removed = { ...second, status: 'withdrawn' };
  assert.equal(publicationLabel(removed), '已撤回');
  assert.equal(mappingReleaseRow(family, [removed, first], []).latest, first);
});

test('task URLs restore the original task independently of browser state', () => {
  assert.deepEqual(parseRoute('#/runs/run_demo'), { page: 'run', id: 'run_demo' });
  assert.deepEqual(parseRoute('#/new?from=run_demo'), { page: 'new', from: 'run_demo' });
  for (const selection of ['mapping_id=version_a', 'draft_id=sample&draft_revision=3']) {
    const launch = `ontology_id=demo&release_id=release_a&${selection}`;
    assert.deepEqual(parseRoute(`#/new?${launch}`), { page: 'new', from: '', release: 'release_a', launch });
  }
  assert.deepEqual(parseRoute('#/new'), { page: 'new', from: '' });
  assert.equal(parseRoute('#/runs/../settings').page, 'tasks');
});

test('definition editor URLs restore create and edit pages without a list selection', () => {
  assert.deepEqual(parseRoute('#/eval-sets'), { page: 'sets' });
  assert.deepEqual(parseRoute('#/eval-sets/new'), { page: 'sets', id: 'new' });
  assert.deepEqual(parseRoute('#/eval-sets/set_demo'), { page: 'sets', id: 'set_demo' });
  assert.deepEqual(parseRoute('#/data-sources'), { page: 'sources' });
  assert.deepEqual(parseRoute('#/data-sources/new'), { page: 'sources', id: 'new' });
  assert.deepEqual(parseRoute('#/data-sources/source_demo'), { page: 'sources', id: 'source_demo' });
  assert.equal(parseRoute('#/eval-sets/../settings').page, 'tasks');
});
test('case imports validate questions and preserve optional references', () => {
  assert.deepEqual(parseCases('[{"question":"Synthetic question","groundTruth":"2"}]'), [
    { question: 'Synthetic question', reference: '2' },
  ]);
  assert.throws(() => parseCases('[{"question":" "}]'), /用例 1/);
  assert.throws(() => parseCases('[{"question":"Synthetic","reference":5}]'), /格式/);
});
test('case imports accept a bare array or a cases wrapper', () => {
  const expected = [{ question: 'Synthetic question', reference: '2' }];
  assert.deepEqual(parseCases('{"cases":[{"question":"Synthetic question","groundTruth":"2"}]}'), expected);
  assert.deepEqual(parseCases('{"cases":[{"question":"Synthetic question","reference":"2"}]}'), expected);
  assert.throws(() => parseCases('{"cases":[{"question":" "}]}'), /用例 1/);
});
test('case imports report wrong structure and wrong count separately', () => {
  for (const text of ['{}', 'null', '"text"', '5', '{"cases":{}}', '{"items":[]}'])
    assert.throws(() => parseCases(text), /最外层应为用例数组/, text);
  const cases = (count) => JSON.stringify(Array.from({ length: count }, () => ({ question: 'Synthetic question' })));
  assert.throws(() => parseCases('[]'), /1-500 条用例，当前文件有 0 条/);
  assert.throws(() => parseCases('{"cases":[]}'), /1-500 条用例，当前文件有 0 条/);
  assert.throws(() => parseCases(cases(501)), /1-500 条用例，当前文件有 501 条/);
  assert.equal(parseCases(cases(500)).length, 500);
  assert.throws(() => parseCases('not json'), /不是有效的 JSON/);
});
test('human override wins and interrupted configuration changes cannot resume', () => {
  assert.equal(
    caseState({ status: 'settled', judgement: { verdict: 'fail' }, override: { verdict: 'pass' } }),
    'pass',
  );
  assert.equal(caseState({ status: 'manual' }), 'manual');
  assert.equal(caseState({ status: 'settled', category: 'clarify', stability: 'stable_fail' }), 'fail');
  assert.equal(caseState({ status: 'settled', category: 'pass', stability: 'stable_pass' }), 'pass');
  assert.equal(caseState({ status: 'settled', category: 'exec_env' }), 'execution_error');
  assert.equal(caseState({ status: 'settled', category: 'judge_error' }), 'judge_error');
  assert.equal(caseState({ status: 'settled', category: 'manual' }), 'manual');
  assert.equal(caseState({ status: 'settled', stability: 'unstable' }), 'fail');
  assert.equal(canResume({ status: 'interrupted', error: { code: 'configuration_changed' } }), false);
  assert.equal(canResume({ status: 'waiting_auth' }), true);
  assert.equal(canResume({ status: 'interrupted', error: { code: 'graph_scope_changed' } }), false);
  assert.equal(canResume({ status: 'interrupted', error: { code: 'graph_check_required' } }), false);
  assert.equal(canResume({ status: 'interrupted', error: { code: 'graph_import_unavailable' } }), true);
});
test('source forms only submit the selected provider and never reconstruct saved secrets', () => {
  const form = sourceFromRecord({
    id: 'source_demo',
    revision: 2,
    mode: 'connection',
    provider: 'nl2sql_http',
    name: 'data_source_demo',
    secret_configured: true,
    connection_view: {
      url: 'https://service.example.net',
      scene: 'workspace_demo',
      evaluation_workspace_id: 'workspace_demo',
    },
  });
  const value = sourcePayload(form);
  assert.ok(!('token' in value.connection));
  assert.ok(!('uri' in value.connection));
  assert.ok(!('tables' in value));
  assert.equal(value.revision, 2);
  const dataset = sourcePayload({
    ...emptySource(),
    name: 'Synthetic dataset',
    mode: 'dataset',
    provider: 'neo4j',
    input_ids: ['input_demo'],
  });
  assert.equal(dataset.provider, 'nl2sql_http');
  assert.deepEqual(dataset.input_ids, ['input_demo']);
  assert.ok(!('connection' in dataset));
});

test('new sources default to an external connection with the consumer graph scope properties', () => {
  const { mode, connection } = emptySource();
  assert.equal(mode, 'connection');
  assert.equal(connection.workspace_property, 'd2o_workspace_id');
  assert.equal(connection.ontology_property, 'd2o_ontology_id');
});

test('model choices show name, model and the consumer default', () => {
  assert.equal(DEFAULT_CONCURRENCY, 4);
  assert.equal(
    modelOptionLabel({ id: 'global:synthetic', name: 'Synthetic', model: 'synthetic-model', is_default: true }),
    'Synthetic · synthetic-model（默认）',
  );
  assert.equal(modelOptionLabel({ id: 'global:synthetic_alt', name: '', model: '' }), 'global:synthetic_alt');
});

test('model choices are grouped by the global and personal consumer pools', () => {
  const global = { id: 'global:synthetic', scope: 'global', name: 'Synthetic', model: 'synthetic-model' };
  const personal = { id: 'user:synthetic_personal', scope: 'user', name: 'Personal', model: 'synthetic-personal' };
  assert.deepEqual(modelOptionGroups([global, personal]), [
    { label: '全局模型池', items: [global] },
    { label: '个人模型池', items: [personal] },
  ]);
  assert.deepEqual(modelOptionGroups([global]).map((group) => group.label), ['全局模型池']);
  assert.deepEqual(modelOptionGroups(undefined), []);
});

test('version column shows the chosen release and the snapshot that ran', () => {
  const snapshot = { kind: 'evaluation_snapshot', version: '0.1.13', release_id: 'release_snapshot', base_release_id: 'release_demo' };
  assert.deepEqual(packageVersions({ base_ref: { version: '0.1.7', release_id: 'release_demo' }, package_ref: snapshot }), {
    base: '0.1.7', baseId: 'release_demo', snapshot: '0.1.13',
  });
  assert.deepEqual(packageVersions({ package_ref: { kind: 'release', version: '0.1.7', release_id: 'release_demo' } }), {
    base: '0.1.7', baseId: 'release_demo', snapshot: '',
  });
  // Older runs only kept the snapshot, so the base version is unknown but its release ID remains.
  assert.deepEqual(packageVersions({ package_ref: snapshot }), { base: '', baseId: 'release_demo', snapshot: '0.1.13' });
});

test('start time prefers when execution began and falls back to creation for queued runs', () => {
  const created = new Date(2026, 0, 2, 3, 4, 5).getTime() / 1000,
    started = new Date(2026, 9, 30, 14, 5, 9).getTime() / 1000;
  assert.deepEqual(runStartTime({ created_at: created, started_at: started }), { date: '2026-10-30', time: '14:05:09' });
  assert.deepEqual(runStartTime({ created_at: created }), { date: '2026-01-02', time: '03:04:05' });
  assert.equal(runStartTime({}), null);
});

test('starting without a judge explains why instead of only disabling the button', () => {
  assert.match(judgeMissingReason({ source: 'disabled', configured: false }), /管理员已停用默认判分模型/);
  assert.match(judgeMissingReason({ source: 'deployment', configured: false }), /没有可用的评测判分模型/);
  assert.match(judgeMissingReason(undefined), /没有可用的评测判分模型/);
});

// Package task rows and run outputs; identifiers are synthetic.
test('package tasks become rows of their newest run', () => {
  const rows = taskRows([{ ontology_id: 'package_demo', run_count: 3, executing: true, latest: { id: 'run_c', status: 'running' } }]);
  assert.deepEqual(rows, [{ id: 'run_c', status: 'running', run_count: 3, package_executing: true, pending_deliveries: undefined, historical_failures: undefined, history_limited: undefined }]);
});

test('artifact state follows the run and generation status', () => {
  assert.equal(artifactState({ status: 'running' }).report, false);
  assert.equal(artifactState({ status: 'completed' }).canRegenerate, true);
  const generating = artifactState({ status: 'completed', artifacts: { status: 'generating', report: 'ready', suggestions: 'generating' } });
  assert.deepEqual([generating.report, generating.suggestions, generating.canRegenerate], [true, false, false]);
  const failed = artifactState({ status: 'failed', artifacts: { status: 'failed', report: 'ready', suggestions: 'failed' } });
  assert.deepEqual([failed.label, failed.report, failed.suggestions, failed.canRegenerate], ['优化建议生成失败', true, false, true]);
  const ready = artifactState({ status: 'completed', artifacts: { status: 'ready', report: 'ready', suggestions: 'ready', revision: 2, generated_at: 1793500000 } });
  assert.equal(ready.suggestions, true);
  assert.match(ready.hint, /^生成于 \S+ \S+ · 第 2 次生成$/);
  const first = artifactState({ status: 'completed', artifacts: { status: 'ready', report: 'ready', suggestions: 'ready', revision: 1, generated_at: 1793500000 } });
  assert.match(first.hint, /^生成于 \S+ \S+$/);
  // While generating, the card says which batch is being waited for and for how long.
  const waiting = (progress) =>
    artifactState({ status: 'completed', artifacts: { status: 'generating', report: 'ready', suggestions: 'generating', progress } }, 1793500000).hint;
  assert.equal(waiting(null), '评测报告已生成，优化建议生成中');
  assert.equal(waiting({ batch: 1, batches: 1, started_at: 1793499990 }), '评测报告已生成，优化建议生成中 · 已等待不到 1 分钟');
  assert.equal(waiting({ batch: 2, batches: 3, started_at: 1793499790 }), '评测报告已生成，优化建议生成中 · 第 2/3 批 · 已等待 3 分钟');
  assert.equal(waiting({ batch: 3, batches: 3, merging: true, started_at: 1793499400 }), '评测报告已生成，优化建议生成中 · 合并各批结果 · 已等待 10 分钟');
  const queued = artifactState({ status: 'completed', artifacts: { status: 'generating', report: 'ready', suggestions: 'generating', queue: 2 } });
  assert.equal(queued.hint, '评测报告已生成，优化建议排队中，前面还有 2 个');
  // A changed verdict rebuilds the report only: kept suggestions stay readable, missing ones wait for regeneration.
  const stale = (suggestions) =>
    artifactState({ status: 'completed', artifacts: { status: 'ready', report: 'ready', suggestions, suggestions_stale: true, revision: 2, generated_at: 1793500000 } });
  assert.deepEqual([stale('ready').label, stale('ready').suggestions, stale('ready').canRegenerate], ['判分已修改', true, true]);
  assert.match(stale('ready').hint, /优化建议基于修改前的判分/);
  assert.deepEqual([stale('pending').suggestions, /点击“重新生成”生成优化建议/.test(stale('pending').hint)], [false, true]);
});

test('notification state explains delivery and when it can be resent', () => {
  assert.equal(notificationState(undefined), null);
  assert.equal(notificationState({ status: 'none' }), null);
  assert.equal(notificationState({ status: 'disabled' }).canRetry, undefined);
  assert.equal(notificationState({ status: 'pending', attempts: 0 }).label, '发送中');
  const retrying = notificationState({ status: 'pending', attempts: 2, last_error: '建模服务返回 503', next_attempt: 1793500000 });
  assert.equal(retrying.canRetry, true);
  assert.match(retrying.hint, /已尝试 2 次（建模服务返回 503）/);
  assert.equal(notificationState({ status: 'rejected', last_error: '建模服务返回 422' }).canRetry, true);
  assert.equal(notificationState({ status: 'delivered', delivered_at: 1793500000 }).label, '已送达');
  const failed = notificationState({ status: 'failed', attempts: 3, last_error: '建模服务返回 404，请检查评测的建模服务地址和通知凭据' });
  assert.deepEqual([failed.label, failed.canRetry], ['通知失败', true]);
  assert.match(failed.hint, /已尝试 3 次（建模服务返回 404/);
});

// How modeling handled a run's suggestions; versions and notes are synthetic.
test('optimization state shows what modeling did with the suggestions', () => {
  assert.equal(optimizationState({}), null);
  assert.equal(optimizationState({ optimization: { status: 'notified' } }).label, '待建模处理');
  assert.equal(optimizationState({ optimization: { status: 'awaiting_review' } }).label, '待负责人确认');
  const done = optimizationState({
    optimization: {
      status: 'modeling_done',
      result: { outcome: 'done', release_id: 'release_next', version: '0.1.2', note: 'Synthetic note', reported_at: 1793500000 },
      history: [{ outcome: 'failed', note: 'Synthetic failure', reported_at: 1793490000 }],
    },
  });
  assert.deepEqual([done.label, done.tone, done.releaseId], ['已处理', 'green', 'release_next']);
  assert.match(done.hint, /^新版本 0\.1\.2 · \S+ \S+ · Synthetic note · 共 2 次回写$/);
  const failed = optimizationState({ optimization: { status: 'modeling_failed', result: { outcome: 'failed', note: 'Synthetic failure' } } });
  assert.deepEqual([failed.label, failed.tone, failed.releaseId], ['处理失败', 'red', undefined]);
});

test('routes and states of consumer feedback runs', () => {
  assert.deepEqual(parseRoute('#/feedback'), { page: 'feedback' });
  assert.deepEqual(parseRoute('#/feedback/run_demo'), { page: 'feedback', id: 'run_demo' });
  assert.deepEqual(parseRoute('#/feedback/package/package_demo-1'), { page: 'feedback', package: 'package_demo-1' });
  assert.deepEqual(parseRoute('#/new?from=run_demo&release_id=release_next'), { page: 'new', from: 'run_demo', release: 'release_next' });
  assert.equal(feedbackStatus({ status: 'collecting' }).label, '收集中');
  assert.equal(feedbackStatus({ status: 'completed' }).label, '生成报告中');
  const review = { status: 'completed', artifacts: { report: 'ready' }, optimization: { status: 'awaiting_review' } };
  assert.equal(feedbackStatus(review).label, '待负责人确认');
  assert.equal(feedbackStatus({ ...review, optimization: { status: 'dismissed', reason: 'Synthetic' } }).hint, 'Synthetic');
});

test('a run shows its score and pass rate, and its cases by verdict', () => {
  const summary = {
    score: 77,
    strict_pass_rate: 8 / 12,
    counts: { pass: 8, partial: 1, fail: 2, execution_error: 1, judge_error: 0, manual: 1, pending: 0, cancelled: 1 },
  };
  assert.deepEqual(resultCounts(summary), { pass: 8, partial: 1, fail: 2, error: 1, manual: 1, todo: 1 });
  assert.equal(scoreText(summary), '77');
  assert.equal(passRate(summary), '67%');
  assert.equal(mainScoreText({ ...summary, strict_score: 73 }), '73');
  // Feedback runs and runs without any case have neither number.
  assert.equal(scoreText({ score: null }), '—');
  assert.equal(mainScoreText({ strict_score: null }), '—');
  assert.equal(passRate({ strict_pass_rate: null }), '—');
  assert.deepEqual(resultCounts(undefined), { pass: 0, partial: 0, fail: 0, error: 0, manual: 0, todo: 0 });
});

test('structured QA connections require a selection including Neo4j imports', () => {
  for (const provider of ['nl2sql_http', 'nl2sql_template', 'neo4j', 'hugegraph', 'api_gateway', 'postgres']) {
    const source = { mode: 'connection', provider };
    assert.equal(requiresLocalMapping(source, false), true);
    assert.equal(requiresLocalMapping(source, true), false);
  }
  assert.equal(requiresLocalMapping({ mode: 'connection', provider: 'neo4j', import_data: true }, false), true);
  for (const mode of ['dataset', 'none']) assert.equal(requiresLocalMapping({ mode }, false), false);
  for (const mode of ['connection', 'workspace']) {
    for (const mapping_requirement of ['required', 'not_applicable', 'optional']) {
      assert.equal(requiresLocalMapping({ mode, target: { mapping_requirement } }, false), mapping_requirement === 'required');
    }
  }
});

test('run details report the frozen Mapping name, release or draft', () => {
  const mapping_snapshot = { family_name: 'Synthetic', mapping_id: 'map_01', version_label: 'V1.1' };
  assert.deepEqual(runMappingInfo({ mapping: true, mapping_snapshot }), { name: 'Synthetic', version: 'V1.1' });
  assert.deepEqual(runMappingInfo({ mapping: true, mapping_snapshot: { family_name: 'Synthetic', draft_id: 'demo', draft_revision: 3 } }),
    { name: 'Synthetic', version: '草稿 · 修订 3' });
  assert.equal(runMappingInfo({ mapping: false }).name, '未使用 Mapping');
});

test('the wizard says which workspace a data source runs in', () => {
  assert.equal(sourceWorkspace(undefined), '选择工作空间');
  assert.equal(sourceWorkspace({ mode: 'dataset' }), '使用评测专用空间');
  assert.equal(sourceWorkspace({ mode: 'connection', provider: 'nl2sql_http' }), '使用评测专用空间');
  const graph = { mode: 'connection', provider: 'neo4j' };
  assert.equal(sourceWorkspace(graph), '请编辑数据源，配置隔离范围');
  assert.equal(sourceWorkspace({ ...graph, workspace_id: 'sample' }), '图数据范围：sample');
  assert.equal(sourceWorkspace({ ...graph, direct_runtime: true }), '使用评测专用空间');
});

test('a stopped run tells how long it took', () => {
  assert.equal(duration({ started_at: 100, finished_at: 472 }), '6 分 12 秒');
  assert.equal(duration({ created_at: 100, finished_at: 140 }), '40 秒');
  assert.equal(duration({ started_at: 100 }), '');
});

test('a waiting run tells whether a newer push carries it', () => {
  const into = { optimization: { status: 'notified', carried_into: { run_id: 'run_newer_demo_0001', at: 1793500000 } } };
  assert.equal(carriedState(into).label, '已合并到 run_newer_de 编号的交付');
  assert.equal(carriedState(into).runId, 'run_newer_demo_0001');
  assert.equal(optimizationState(into).runId, 'run_newer_demo_0001');
  assert.match(optimizationState(into).hint, /建模还没处理/);
  const out = { optimization: { status: 'notified', slid_out: { run_id: 'run_newest_demo', at: 1 } } };
  assert.equal(carriedState(out).label, '未能一起带上');
  assert.equal(carriedState({ optimization: { status: 'modeling_done', carried_into: { run_id: 'x' } } }), null);
  assert.deepEqual(
    carryoverCounts({ rounds: [{ cases: 2, items: 1 }, { cases: 1, items: 0 }], slid_out: [{ run_id: 'old' }] }),
    { rounds: 2, cases: 3, items: 1, slidOut: 1 },
  );
  assert.deepEqual(carryoverCounts(null), { rounds: 0, cases: 0, items: 0, slidOut: 0 });
});

import {
  concurrencyLimits,
  isSolverRun,
  parseSolverCases,
  solverCasePayload,
  solverCaseRows,
  assertionNote,
} from '../src/domain.js';

// Solver validation cases are synthetic.
test('solver validation runs use their own concurrency defaults', () => {
  assert.deepEqual(concurrencyLimits('solver'), { default: 1, max: 4 });
  assert.deepEqual(concurrencyLimits('data'), { default: DEFAULT_CONCURRENCY, max: MAX_CONCURRENCY });
  assert.equal(isSolverRun({ run_type: 'solver' }), true);
  assert.equal(isSolverRun({}), false);
});

test('solver case rows round-trip through the API payload', () => {
  const cases = [{ id: 'case_1', name: '两个项目', solver_key: 'plan_route', arguments: { items: [1, 2] }, expected_candidate_count: 4 }];
  const rows = solverCaseRows(cases);
  assert.equal(rows[0].argumentsText, JSON.stringify({ items: [1, 2] }, null, 2));
  assert.deepEqual(solverCasePayload(rows), cases);
  assert.deepEqual(solverCasePayload([{ ...rows[0], expected: '', question: '  ' }]), [
    { id: 'case_1', name: '两个项目', solver_key: 'plan_route', arguments: { items: [1, 2] } },
  ]);
});

test('solver case payload names the first invalid row', () => {
  const row = { id: 'case_1', name: 'x', solver_key: 'plan_route', argumentsText: '{}', question: '', expected: '' };
  assert.throws(() => solverCasePayload([{ ...row, argumentsText: '{' }]), /用例 1 的入参不是有效的 JSON/);
  assert.throws(() => solverCasePayload([{ ...row, argumentsText: '[]' }]), /须为 JSON 对象/);
  assert.throws(() => solverCasePayload([row, { ...row }]), /用例 2 的标识/);
  assert.throws(() => solverCasePayload([{ ...row, solver_key: '' }]), /请选择或填写有效的求解操作/);
  assert.throws(() => solverCasePayload([{ ...row, expected: '1.5' }]), /期望候选数/);
  assert.throws(() => solverCasePayload([]), /1-20/);
});

test('solver cases import from an array or a cases object, as exported by modeling', () => {
  const exported = JSON.stringify({ cases: [{ id: 'legacy_1', name: '旧用例', solver_key: 'plan_route', arguments: { a: 1 } }] });
  const rows = parseSolverCases(exported);
  assert.equal(rows[0].id, 'legacy_1');
  assert.equal(parseSolverCases(JSON.stringify([{ solver_key: 'plan_route', arguments: {} }]))[0].id, 'case_1');
  assert.throws(() => parseSolverCases('{"items": []}'), /cases 数组/);
  assert.throws(() => parseSolverCases('not json'), /有效的 JSON/);
});

test('assertion notes explain candidate counts and failing paths', () => {
  assert.equal(assertionNote({ name: 'candidate_count', expected: 4, actual: 3 }), '期望 4，实际 3');
  assert.equal(assertionNote({ name: 'arguments_match', diff: ['items[0].id'] }), 'items[0].id');
  assert.equal(assertionNote({ name: 'evidence', missing: ['job_id'] }), 'job_id');
});

test('delivery content and transport are distinct from modeling completion', () => {
  const run = { optimization: { status: 'notified' }, delivery: { state: 'none' }, notification: { status: 'delivered' } };
  assert.equal(optimizationState(run).label, '无需优化');
  assert.equal(optimizationState({ ...run, delivery: { state: 'actionable' } }).label, '待建模处理');
  assert.equal(optimizationState({ ...run, delivery: { state: 'actionable' }, notification: { status: 'failed' } }).label, '同步失败');
  assert.equal(optimizationState({ ...run, delivery: { state: 'actionable' }, notification: undefined }).label, '待同步');
  assert.equal(optimizationState({ ...run, delivery: { state: 'pending' } }).label, '交付内容生成中');
  assert.equal(optimizationState({ ...run, delivery: { state: 'diagnose' } }).label, '需诊断');
  assert.equal(optimizationState({ ...run, delivery: { state: 'unknown' } }).label, '待核实优化内容');
  assert.equal(optimizationState({ ...run, optimization: { status: 'modeling_done', result: { version: '0.2.0' } } }).label, '已处理');
  // 建模核对后最新版本已解决、没有发布新版本：同样是已处理，说明核对的版本
  const resolved = { status: 'modeling_done', result: { outcome: 'resolved', version: '0.1.9' } };
  assert.equal(optimizationState({ ...run, optimization: resolved }).label, '已处理');
  assert.match(optimizationState({ ...run, optimization: resolved }).hint, /^最新版本已解决（核对 0\.1\.9）/);
  assert.equal(handledText({ outcome: 'done', version: '0.2.0' }), '新版本 0.2.0');
  assert.deepEqual(parseRoute('#/new?run_type=solver'), { page: 'new', from: '', runType: 'solver' });
});

test('synthetic query requirements survive JSON import without rewriting question or reference', () => {
  const item = { question: 'Synthetic query', reference: '2', execution_mode: 'business_query' };
  assert.deepEqual(parseCases(JSON.stringify([item])), [item]);
  assert.throws(() => parseCases(JSON.stringify([{ ...item, execution_mode: 'invalid' }])), /执行要求/);
});

test('the isolation scope of an external connection is read and checked like the backend', () => {
  const graph = { mode: 'connection', provider: 'neo4j', import_data: false, connection_view: { workspace_value: 'workspace_demo' } };
  assert.equal(needsScope(graph), true);
  assert.equal(needsScope({ mode: 'dataset' }), false);
  assert.deepEqual(scopeOf(graph), {
    workspace_property: 'd2o_workspace_id',
    workspace_value: 'workspace_demo',
    ontology_property: '',
    ontology_value: '',
  });
  assert.deepEqual(scopeErrors(graph, scopeOf(graph)), {});
  // 对应值的规则与后端一致；Ontology 隔离字段只有导入图数据时必填，且不能与 Workspace 隔离字段相同
  assert.deepEqual(scopeErrors(graph, { ...scopeOf(graph), workspace_value: 'External Value' }), {});
  assert.match(scopeErrors({...graph, import_data: true}, { ...scopeOf(graph), workspace_value: 'External Value' }).workspace_value, /小写字母开头/);
  assert.equal(scopeErrors(graph, { ...scopeOf(graph), workspace_value: '' }).workspace_value, '请填写 Workspace 隔离值');
  assert.deepEqual(scopeErrors(graph, { ...scopeOf(graph), ontology_property: '' }), {});
  assert.ok(scopeErrors({ ...graph, import_data: true }, { ...scopeOf(graph), ontology_property: '' }).ontology_property);
  assert.ok(scopeErrors(graph, { ...scopeOf(graph), ontology_property: 'd2o_workspace_id' }).ontology_property);
  assert.equal(scopeErrors(graph, { ...scopeOf(graph), workspace_property: '评测空间' }).workspace_property, undefined);
  const sql = { mode: 'connection', provider: 'nl2sql_http', connection_view: {} };
  assert.deepEqual(scopeOf(sql), { evaluation_workspace_id: '' });
  assert.equal(scopeErrors(sql, scopeOf(sql)).evaluation_workspace_id, '请先选择或新建工作空间');
  assert.deepEqual(scopeErrors(sql, { evaluation_workspace_id: 'workspace_sql_demo' }), {});
});

test('legacy and direct graph connections must be scoped before Mapping or QA', () => {
  for (const provider of ['neo4j', 'hugegraph']) {
    const source = { mode: 'connection', provider, direct_runtime: true, graph_scope: { workspace_value: '  ' } };
    assert.match(graphScopeProblem(source), /Workspace 隔离值/);
    source.graph_scope = { workspace_value: 'region', workspace_property: '' };
    assert.match(graphScopeProblem(source), /Workspace 隔离字段/);
    source.graph_scope.workspace_property = 'region_id';
    assert.equal(graphScopeProblem(source), '');
    assert.equal(scopeOf(source).ontology_property, '');
    assert.ok(scopeErrors(source, { ...source.graph_scope, ontology_value: 'unused' }).ontology_value);
    assert.equal(graphScopeProblem({ ...source, mode: 'workspace', graph_scope: {} }), '');
  }
});

test('graph reads preserve explicit values and clear disabled or import-only overrides', () => {
  for (const provider of ['neo4j', 'hugegraph']) {
    const form = { ...emptySource(), provider, connection: { workspace_property: 'region', workspace_value: ' Area 02 ',
      ontology_property: 'catalog', ontology_value: ' custom ' } };
    const saved = sourcePayload(form).connection;
    assert.equal(saved.workspace_value, 'Area 02');
    assert.equal(saved.ontology_value, 'custom');
    assert.equal(scopeOf({ provider, graph_scope: saved }).ontology_value, 'custom');
    form.connection.ontology_property = ' ';
    assert.equal(sourcePayload(form).connection.ontology_value, '');
    assert.equal(sourcePayload({ ...form, mode: 'dataset' }).connection, undefined);
  }
  const form = { ...emptySource(), provider: 'neo4j', import_data: true };
  form.connection.ontology_value = 'previous';
  assert.equal(sourcePayload(form).connection.ontology_value, '');
});

test('uploaded data and Neo4j import require preview, query-only connections do not', () => {
  assert.equal(requiresSourcePreview({ mode: 'dataset', provider: 'nl2sql_http' }), true);
  assert.equal(requiresSourcePreview({ mode: 'connection', provider: 'neo4j', import_data: true }), true);
  assert.equal(requiresSourcePreview({ mode: 'connection', provider: 'neo4j', import_data: false }), false);
  assert.equal(requiresSourcePreview({ mode: 'connection', provider: 'nl2sql_http', import_data: false }), false);
  assert.equal(requiresSourcePreview({ mode: 'none' }), false);
  assert.equal(requiresSourcePreview(undefined), false);
});

// decision.v2 cases carry a golden-shaped expectation; operation lists and evidence are synthetic.
test('solver case expectations round-trip and are checked like golden cases', () => {
  const expect = { status: 'feasible', objectives: { total_cost: '12.34' }, plan: { rows: [] }, constraints_ok: true };
  const cases = [{ id: 'case_1', name: '三月', solver_key: 'cut_route', arguments: { plan_month: '2026-03' }, expect }];
  const rows = solverCaseRows(cases);
  assert.equal(rows[0].expectText, JSON.stringify(expect, null, 2));
  assert.deepEqual(solverCasePayload(rows), cases);
  assert.equal(parseSolverCases(JSON.stringify(cases))[0].expectText, JSON.stringify(expect, null, 2));
  const row = { ...rows[0], expectText: '' };
  assert.equal('expect' in solverCasePayload([row])[0], false);
  assert.throws(() => solverCasePayload([{ ...row, expectText: '{' }]), /期望结果不是有效的 JSON/);
  assert.throws(() => solverCasePayload([{ ...row, expectText: '{"status": "done"}' }]), /feasible 或 infeasible/);
  assert.throws(() => solverCasePayload([{ ...row, expectText: '{"status": "feasible", "x": 1}' }]), /只能包含/);
  assert.throws(() => solverCasePayload([{ ...row, expectText: '{"status": "infeasible", "plan": {}}' }]), /期望无可行解时/);
  assert.throws(() => solverCasePayload([{ ...row, expectText: '{"status": "feasible", "objectives": [1]}' }]), /目标值/);
  assert.throws(
    () => solverCasePayload([{ ...row, expectText: '{"status": "feasible", "constraints_ok": 1}' }]),
    /constraints_ok/,
  );
});

test('only v1 profile operations need a Neo4j source; golden import needs v2 cases', () => {
  const v1 = { solver_key: 'plan_route', contract: 'profile.v1' };
  const v2 = { solver_key: 'cut_route', contract: 'decision.v2', golden_case_count: 2 };
  assert.equal(solverContract({ solver_key: 'old' }), 'profile.v1');
  assert.equal(solverNeedsGraph(null), true);
  assert.equal(solverNeedsGraph([v2, { ...v2, contract: 'dual' }]), false);
  assert.equal(solverNeedsGraph([v1, v2]), true);
  assert.equal(hasGoldenCases([v1, { ...v2, golden_case_count: 0 }]), false);
  assert.equal(hasGoldenCases([v1, v2]), true);
});

test('v2 evidence and assertions read as text', () => {
  assert.equal(evidenceText({ total_cost: '12.34', switches: null }), 'total_cost=12.34，switches=—');
  assert.equal(evidenceText(true), '是');
  assert.equal(evidenceText('job_v2'), 'job_v2');
  for (const name of ['infeasible', 'objectives', 'plan', 'constraints_ok']) assert.ok(ASSERTION_TITLES[name]);
  assert.equal(
    assertionNote({ name: 'objectives', diff: ['total_cost：实际 20.00，预期 12.34'] }),
    'total_cost：实际 20.00，预期 12.34',
  );
});
