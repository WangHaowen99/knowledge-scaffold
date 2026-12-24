import test from 'node:test';
import assert from 'node:assert/strict';
import {
  COMPARISON_CLASS,
  COMPARISON_VERDICT,
  FLAG_DESCRIPTIONS,
  buildComparisonPayload,
  comparisonHeadline,
  eligibleSourceRuns,
  formatGateSetTitle,
  gateSplitLabel,
  parseCases,
  parseRoute,
  preserveCaseFields,
  resolvePackageLabel,
  resolveReleaseVersion,
  sourceRunLabel,
} from '../src/domain.js';

test('parseRoute resolves compare, gate-sets and patterns pages', () => {
  assert.deepEqual(parseRoute('#/compare?source_run_id=r1'), { page: 'compare', sourceRunId: 'r1' });
  assert.deepEqual(parseRoute('#/compare?source_run_id=r1&candidate_release_id=rel_2'), {
    page: 'compare',
    sourceRunId: 'r1',
    candidateReleaseId: 'rel_2',
  });
  assert.deepEqual(parseRoute('#/comparisons/cmp_123'), { page: 'compare', id: 'cmp_123' });
  assert.deepEqual(parseRoute('#/gate-sets'), { page: 'gateSets' });
  assert.deepEqual(parseRoute('#/patterns'), { page: 'patterns' });
});

test('parseCases preserves E-08 extended fields and rejects split on import', () => {
  const parsed = parseCases(JSON.stringify([
    {
      case_id: 'c_abc123456789',
      question: '营收是多少？',
      reference: '100',
      critical: true,
      tags: { objects: ['order'] },
      expect: { values: [{ label: '营收', value: 100 }] },
    },
  ]));
  assert.equal(parsed.length, 1);
  assert.equal(parsed[0].case_id, 'c_abc123456789');
  assert.equal(parsed[0].critical, true);
  assert.deepEqual(parsed[0].tags, { objects: ['order'] });
  assert.deepEqual(parsed[0].expect, { values: [{ label: '营收', value: 100 }] });

  assert.throws(
    () => parseCases(JSON.stringify([{ question: 'q1', split: 'holdout' }])),
    /split/,
  );
});

test('preserveCaseFields keeps E-08 extended fields without keeping split', () => {
  const saved = preserveCaseFields({
    case_id: 'c_0123456789ab',
    case_rev: 2,
    question: '  营收是多少？ ',
    reference: ' 100 ',
    critical: true,
    allow_clarification: true,
    expect: { values: [{ label: '营收', value: 100 }] },
    tags: { objects: ['order'] },
    split: 'holdout',
  });
  assert.equal(saved.case_id, 'c_0123456789ab');
  assert.equal(saved.critical, true);
  assert.deepEqual(saved.expect, { values: [{ label: '营收', value: 100 }] });
  assert.equal('split' in saved, false);
});

test('comparisonHeadline formats stage 1 verdicts and P0 note cleanly', () => {
  assert.equal(comparisonHeadline({ result: { verdict: 'non_inferior' } }), COMPARISON_VERDICT.non_inferior[0]);
  assert.equal(comparisonHeadline({ result: { verdict: null, note: '单次运行，噪声未标定，仅供参考' } }), '单次运行，噪声未标定，仅供参考');
  assert.ok(COMPARISON_CLASS.fixed && FLAG_DESCRIPTIONS.F5);
});

test('eligibleSourceRuns filters data runs for package and excludes feedback/comparison sub-runs', () => {
  const runs = [
    { id: 'r_data_ok', run_type: 'data', base_ref: { ontology_id: 'pkg_a', version: '0.1.5' }, eval_set_name: '评测集A', workspace: 'ws1', status: 'completed' },
    { id: 'r_data_ok', run_type: 'data', base_ref: { ontology_id: 'pkg_a', version: '0.1.5' } },
    { id: 'r_feedback', run_type: 'data', origin: 'consumer_feedback', base_ref: { ontology_id: 'pkg_a' } },
    { id: 'r_solver', run_type: 'solver', base_ref: { ontology_id: 'pkg_a' } },
    { id: 'r_cmp_arm', run_type: 'data', comparison: { id: 'cmp_1', arm: 'baseline' }, base_ref: { ontology_id: 'pkg_a' } },
    { id: 'r_other_pkg', run_type: 'data', base_ref: { ontology_id: 'pkg_b' } },
  ];
  const filtered = eligibleSourceRuns(runs, 'pkg_a');
  assert.deepEqual(filtered.map((r) => r.id), ['r_data_ok']);
  assert.match(sourceRunLabel(filtered[0]), /#r_data_o.*0\.1\.5.*评测集A.*空间 ws1/);
});

test('buildComparisonPayload sends source_run_id or explicit config with workspace validation', () => {
  const baseForm = {
    ontology_id: 'pkg_a',
    baseline_release_id: 'rel_1',
    candidate_release_id: 'rel_2',
    purpose: 'explore',
    source_run_id: '',
    eval_set_id: 'set_1',
    data_source_id: '',
    workspace_id: 'ws_1',
  };
  const withRun = buildComparisonPayload({ ...baseForm, source_run_id: 'run_1' });
  assert.equal(withRun.source_run_id, 'run_1');
  assert.equal('config' in withRun, false);

  const withConfig = buildComparisonPayload(baseForm);
  assert.deepEqual(withConfig.config, { eval_set_id: 'set_1', workspace_id: 'ws_1' });

  assert.throws(
    () => buildComparisonPayload({ ...baseForm, workspace_id: '' }),
    /工作空间/,
  );

  const datasetOnly = buildComparisonPayload(
    { ...baseForm, data_source_id: 'ds_1', workspace_id: '' },
    [{ id: 'ds_1', mode: 'dataset' }],
  );
  assert.deepEqual(datasetOnly.config, { eval_set_id: 'set_1', data_source_id: 'ds_1' });
});

test('UI label helpers format package names, release versions and Chinese gate splits', () => {
  const packages = [{ ontology_id: 'pkg_uuid_1', name: '演示业务知识包' }];
  const releases = [
    { release_id: 'rel_aaa11111', version: '0.1.5' },
    { release_id: 'rel_bbb22222', version: '0.1.6' },
  ];
  assert.equal(resolvePackageLabel('pkg_uuid_1', packages), '演示业务知识包');
  assert.equal(resolvePackageLabel('pkg_uuid_1', packages, '服务端包名'), '服务端包名');
  assert.equal(resolveReleaseVersion({ release_id: 'rel_aaa11111', version: '0.1.5' }, []), '0.1.5');
  assert.equal(resolveReleaseVersion({ release_id: 'rel_aaa11111' }, releases), '0.1.5');
  assert.equal(resolveReleaseVersion('rel_bbb22222', releases), '0.1.6');
  assert.equal(resolveReleaseVersion('rel_unknown_id', releases), '#rel_unkn');
  assert.equal(gateSplitLabel('holdout'), '留出题');
  assert.equal(gateSplitLabel('regression'), '回归题');
  assert.equal(gateSplitLabel('capability'), '能力题');
  assert.equal(gateSplitLabel('candidate'), '候选题');
  assert.equal(
    formatGateSetTitle({ ontology_id: 'pkg_uuid_1', name: 'pkg_uuid_1 门禁评测集' }, '演示业务知识包'),
    '演示业务知识包 门禁评测集',
  );
});
