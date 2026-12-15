// All package identities and payloads in these tests are synthetic.
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  HUB_QUERY_API_DOCS,
  formatHubQueryApiDocMarkdown,
} from '../src/lib/hubQueryApiDocs.js';
import {
  HUB_PREVIEW_LIMIT,
  buildHubCurlCommand,
  buildHubImportBody,
  canPreviewHubFile,
  emptyHubPage,
  hubFileUnavailableText,
  hubCommitSourceLabel,
  hubIterationCommits,
  hubIterationRangeText,
  hubPackageCurlPaths,
  hubPackageVersion,
  hubReleasePublisher,
  hubReleaseSummary,
  hubReleaseSummaryBadge,
  hubReleaseTimeValue,
  maskHubCurlCommand,
  mergeHubPage,
  normalizeHubOrigin,
  shouldLoadHubPageOnScroll,
} from '../src/lib/hubPackageMetadataView.js';

const QUERY_TOKEN = `hubq_${'a'.repeat(32)}.${'b'.repeat(43)}`;

test('next_offset drives short pages and duplicate IDs are appended only once', () => {
  const first = mergeHubPage(emptyHubPage(), {
    items: [{ release_id: 'release_1' }, { release_id: 'release_2' }],
    total: 5, offset: 0, limit: 20, next_offset: 2,
  });
  assert.equal(first.next_offset, 2);
  const second = mergeHubPage(first, {
    items: [{ release_id: 'release_2' }, { release_id: 'release_3' }],
    total: 5, offset: 2, limit: 20, next_offset: 7,
  });
  assert.deepEqual(second.items.map((item) => item.release_id), ['release_1', 'release_2', 'release_3']);
  assert.equal(second.offset, 2);
  assert.equal(second.next_offset, 7);
  const last = mergeHubPage(second, {
    items: [{ path: 'objects/demo.md' }], total: 8, offset: 7, limit: 20, next_offset: null,
  }, (item) => item.path);
  assert.equal(last.items.length, 4);
  assert.equal(last.next_offset, null);
});

test('scroll loading waits for the real bottom and never duplicates an active request', () => {
  const page = { next_offset: 12 };
  assert.equal(shouldLoadHubPageOnScroll(
    { scrollTop: 90, clientHeight: 100, scrollHeight: 200 }, page, false), true);
  assert.equal(shouldLoadHubPageOnScroll(
    { scrollTop: 10, clientHeight: 100, scrollHeight: 200 }, page, false), false);
  assert.equal(shouldLoadHubPageOnScroll(
    { scrollTop: 90, clientHeight: 100, scrollHeight: 200 }, page, true), false);
  assert.equal(shouldLoadHubPageOnScroll(
    { scrollTop: 90, clientHeight: 100, scrollHeight: 200 }, { next_offset: null }, false), false);
  assert.equal(shouldLoadHubPageOnScroll(
    { scrollTop: 0, clientHeight: 100, scrollHeight: 80 }, page, false), false);
});

test('release display falls back to committed_at, unknown publisher and empty summary', () => {
  const committedAt = '2026-01-02T00:00:00+00:00';
  assert.equal(hubReleaseTimeValue({ published_at: '', committed_at: committedAt }), committedAt);
  assert.equal(hubReleasePublisher({ publisher: null }), '发布人未知');
  assert.equal(hubReleasePublisher({ publisher: { sub: '  ' } }), '发布人未知');
  assert.equal(hubReleasePublisher({ publisher: { sub: ' operator_a ' } }), 'operator_a');
  assert.equal(hubReleaseSummary({ summary_text: ' \n ' }), '暂无摘要');
  assert.equal(hubReleaseSummary({ summary_text: 'Synthetic summary' }), 'Synthetic summary');
  assert.equal(hubPackageVersion({ latest_release_version: '1.2.0', version: 'snapshot' }), '1.2.0');
});

test('import payload is frozen to the selected release and digest', () => {
  const body = buildHubImportBody(
    { ontology_id: 'package_demo' },
    { release_id: 'release_fixed', package_digest: 'a'.repeat(64) },
    '  project_alpha  ',
  );
  assert.deepEqual(body, {
    name: 'project_alpha', ontology_id: 'package_demo',
    release_id: 'release_fixed', package_digest: 'a'.repeat(64),
  });
  assert.equal(buildHubImportBody({ ontology_id: 'package_demo' }, null, 'project_alpha'), null);
});

test('only current text files no larger than 1 MiB are previewed', () => {
  assert.equal(canPreviewHubFile({ is_text: true, after: { size: HUB_PREVIEW_LIMIT } }), true);
  assert.equal(canPreviewHubFile({ is_text: true, after: { size: HUB_PREVIEW_LIMIT + 1 } }), false);
  assert.equal(canPreviewHubFile({ is_text: false, after: { size: 10 } }), false);
  assert.equal(canPreviewHubFile({ is_text: true, after: null }), false);
  assert.match(hubFileUnavailableText('binary_file'), /二进制/);
  assert.match(hubFileUnavailableText('invalid_utf8'), /UTF-8/);
  assert.match(hubFileUnavailableText('text_too_large'), /超过/);
  assert.match(hubFileUnavailableText('text_too_complex'), /行数或单行长度/);
});

test('curl paths distinguish account packages, package versions and one selected release', () => {
  assert.deepEqual(hubPackageCurlPaths('package/demo', 'release/a'), {
    account: '/api/hub/packages',
    versions: '/api/hub/packages/package%2Fdemo/releases',
    release: '/api/hub/package-metadata/package%2Fdemo/changes/release%2Fa',
  });
  assert.deepEqual(hubPackageCurlPaths('package_demo'), {
    account: '/api/hub/packages', versions: '/api/hub/packages/package_demo/releases', release: '',
  });
  assert.deepEqual(hubPackageCurlPaths(''), {
    account: '/api/hub/packages', versions: '', release: '',
  });
});

test('curl target can use a deployment machine IP without claiming connectivity', () => {
  const origin = normalizeHubOrigin('http://192.0.2.10:5100/');
  const command = buildHubCurlCommand({
    origin, path: '/api/hub/packages', queryToken: QUERY_TOKEN,
  });
  assert.match(command, /http:\/\/192\.0\.2\.10:5100\/api\/hub\/packages/);
  assert.equal(normalizeHubOrigin('https://service.example.net/'), 'https://service.example.net');
  for (const invalid of [
    '192.0.2.10:5100', '0.0.0.0:5100', 'http://0.0.0.0:5100',
    'http://user@example.com', 'http://service.example.net/api',
    'ftp://service.example.net',
  ]) {
    assert.throws(() => normalizeHubOrigin(invalid));
  }
});

test('curl uses only the issued query credential as its Bearer', () => {
  const command = buildHubCurlCommand({
    origin: 'https://service.example.net',
    path: hubPackageCurlPaths('package_demo', 'release_demo').release,
    queryToken: QUERY_TOKEN,
  });
  assert.doesNotMatch(command, /offset=|limit=/);
  assert.match(command, /^curl --fail --silent --show-error --request GET/);
  assert.match(command, /https:\/\/service\.example\.net\/api\/hub\/package-metadata/);
  assert.ok(command.includes(`Authorization: Bearer ${QUERY_TOKEN}`));
  assert.match(command, /Accept: application\/json/);
  assert.doesNotMatch(command, /HUB_METADATA_QUERY_SERVICE_TOKEN|X-Hub-Service-Token/);
  for (const queryToken of ['', 'synthetic.jwt.token', `${QUERY_TOKEN}\n`]) {
    assert.throws(() => buildHubCurlCommand({
      origin: 'https://service.example.net', path: '/api/hub/packages', queryToken,
    }), /查询凭证不可用/);
  }
});

test('curl preview masks the entire query credential', () => {
  const command = buildHubCurlCommand({
    origin: 'https://service.example.net', path: '/api/hub/packages', queryToken: QUERY_TOKEN,
  });
  const masked = maskHubCurlCommand(command);
  assert.doesNotMatch(masked, /hubq_|[ab]{20}/);
  assert.match(masked, /Authorization: Bearer \*\*\*\*\*\*\*\*/);
});

test('release summary text and badge reflect pending, failed, manual, ai and rule states', () => {
  assert.equal(hubReleaseSummary({ summary_status: 'pending', summary_source: 'ai', summary_text: '' }), '待生成中');
  assert.equal(hubReleaseSummary({ summary_status: 'failed', summary_source: 'ai', summary_text: '' }), '生成失败，可重试');
  assert.equal(hubReleaseSummary({ summary_status: 'ready', summary_source: 'manual', summary_text: '手填摘要' }), '手填摘要');
  assert.deepEqual(hubReleaseSummaryBadge({ summary_status: 'pending', summary_source: 'ai' }), { text: 'AI 摘要待生成中', color: 'processing' });
  assert.deepEqual(hubReleaseSummaryBadge({ summary_status: 'failed', summary_source: 'ai' }), { text: 'AI 摘要生成失败', color: 'error' });
  assert.deepEqual(hubReleaseSummaryBadge({ summary_status: 'ready', summary_source: 'manual' }), { text: '发布时手填', color: 'green' });
  assert.deepEqual(hubReleaseSummaryBadge({ summary_status: 'ready', summary_source: 'ai' }), { text: 'AI 生成', color: 'purple' });
  assert.deepEqual(hubReleaseSummaryBadge({ summary_status: 'ready', summary_source: 'rule' }), { text: '根据版本文件差异生成', color: 'blue' });
});

test('hub query API docs cover all three endpoints and render valid Markdown tables', () => {
  for (const key of ['account', 'versions', 'release']) {
    const doc = HUB_QUERY_API_DOCS[key];
    assert.ok(doc && doc.fields.length > 0);
    const md = formatHubQueryApiDocMarkdown(doc);
    assert.match(md, new RegExp(`^## ${doc.title}`));
    assert.match(md, /\| 字段名 \| 类型 \| 含义 \| 用途说明 \|/);
  }
  const releaseMd = formatHubQueryApiDocMarkdown(HUB_QUERY_API_DOCS.release);
  assert.match(releaseMd, /summary_status/);
  assert.match(releaseMd, /summary_source/);
  assert.match(releaseMd, /summary_text/);
  assert.match(releaseMd, /iteration_commits/);
});

test('iteration commit helpers format source labels, range notice and empty fallback', () => {
  assert.equal(hubCommitSourceLabel('assistant'), '助手');
  assert.equal(hubCommitSourceLabel('mcp'), 'MCP');
  assert.equal(hubCommitSourceLabel('web'), '网页');
  assert.deepEqual(hubIterationCommits({ iteration_commits: [{ commit: 'abc' }] }), [{ commit: 'abc' }]);
  assert.deepEqual(hubIterationCommits({}), []);
  assert.match(
    hubIterationRangeText({ version: '0.1.3', previous_version: '0.1.2' }),
    /当前版本（0\.1\.3）较上一个版本（0\.1\.2）之间/,
  );
  assert.match(
    hubIterationRangeText({ version: '0.1.1', previous_version: null }),
    /首个正式版本/,
  );
});
