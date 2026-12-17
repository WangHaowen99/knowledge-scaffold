import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Descriptions, Empty, Input, Select, Spin, Table, Tabs, Tag, Timeline, Tooltip, Typography } from 'antd';
import { ArrowLeft, Download, GitCommitHorizontal, Search } from 'lucide-react';
import { useApp } from '../../app/context.js';
import { createLatestRequest } from '../../lib/latestRequest.js';
import { debounceValue } from '../../lib/packageCompareView.js';
import {
  HUB_FILE_CATEGORY,
  HUB_FILE_STATUS,
  HUB_PREVIEW_LIMIT,
  canPreviewHubFile,
  emptyHubPage,
  formatHubBytes,
  formatHubDateTime,
  hubCategoryLabel,
  hubCommitSourceLabel,
  hubFileUnavailableText,
  hubIterationCommits,
  hubIterationRangeText,
  hubMetadataError,
  hubReleasePublisher,
  hubReleaseSummary,
  hubReleaseSummaryBadge,
  hubReleaseTimeValue,
  hubStatusLabel,
  mergeHubPage,
  normalizeHubPage,
  shouldLoadHubPageOnScroll,
} from '../../lib/hubPackageMetadataView.js';
import ReadonlyPackageDiff from '../publish/ReadonlyPackageDiff.jsx';

const STATUS_COLOR = { added: 'green', deleted: 'red', modified: 'orange', unchanged: 'default' };
const CATEGORY_OPTIONS = [{ value: '', label: '全部类别' },
  ...Object.entries(HUB_FILE_CATEGORY).map(([value, label]) => ({ value, label }))];
const STATUS_OPTIONS = [{ value: '', label: '全部变化' },
  ...Object.entries(HUB_FILE_STATUS).filter(([value]) => value !== 'unchanged')
    .map(([value, label]) => ({ value, label }))];

function RequestError({ title, error, onRetry }) {
  if (!error) return null;
  return <Alert className="hub-inline-alert" type="error" showIcon message={title}
    description={hubMetadataError(error)} action={onRetry && <Button size="small" onClick={onRetry}>重试</Button>} />;
}

function VersionAssociation({ title, reference, navigateLabel, onNavigate, loading }) {
  const value = reference || {};
  return <div className="hub-version-reference">
    <Descriptions title={title} column={1} size="small" items={[
      { key: 'version', label: '版本', children: value.version || '—' },
      { key: 'release', label: 'Release ID', children: value.release_id || '—' },
      { key: 'digest', label: '包摘要', children: value.package_digest || '—' },
      { key: 'published', label: '发布时间', children: formatHubDateTime(value.published_at) },
      { key: 'publisher', label: '发布人', children: hubReleasePublisher(value) },
    ]} />
    {reference?.release_id && onNavigate && <Button type="link" size="small" loading={loading}
      onClick={() => onNavigate(reference)}>{navigateLabel}</Button>}
  </div>;
}

function VersionOverview({
  release, onNavigateRelease, jumpingReleaseId, onRetrySummary, retryingSummary, retrySummaryError,
}) {
  const summary = release.summary;
  const counts = summary?.files || {};
  const changedTotal = (counts.added || 0) + (counts.deleted || 0) + (counts.modified || 0);
  const categories = Object.entries(summary?.categories || {}).map(([key, value]) => ({ key, ...value }));
  const affected = summary?.affected_categories || [];
  const badge = hubReleaseSummaryBadge(release);
  const isPending = release?.summary_status === 'pending';
  const isFailed = release?.summary_status === 'failed';
  return <div className="hub-detail-tab hub-overview-tab">
    <section className="hub-summary-block">
      <div className="hub-section-title">
        <b>版本差异摘要</b>
        <Tag color={badge.color}>{badge.text}</Tag>
        {isFailed && onRetrySummary && (
          <Button size="small" loading={retryingSummary} onClick={() => onRetrySummary(release)}>重新生成</Button>
        )}
      </div>
      {isPending ? (
        <Alert type="info" showIcon message="待生成中"
          description="AI 正在后台对比本次与上一正式版并提炼变更摘要，完成后将自动回填到当前版本详情。" />
      ) : isFailed ? (
        <Alert type="warning" showIcon message="生成失败，可重试"
          description={retrySummaryError ? hubMetadataError(retrySummaryError) : 'AI 变更摘要生成未完成，版本文件与统计仍可正常查看和导入。'}
          action={onRetrySummary && <Button size="small" loading={retryingSummary} onClick={() => onRetrySummary(release)}>重试</Button>} />
      ) : (
        <pre className="hub-summary-text">{hubReleaseSummary(release)}</pre>
      )}
      {!summary && <Alert type="info" showIcon message="该版本没有可用的变更统计"
        description="仍可选择其他详情页查看文件，或下载完整 ZIP；摘要不可用不会阻止下载和导入。" />}
    </section>
    {summary && <>
      {changedTotal === 0 && <Alert type="info" showIcon message="当前版本没有新增、删除或修改的文件" />}
      <div className="hub-summary-stats">
        {Object.entries(HUB_FILE_STATUS).map(([key, label]) => <div key={key} className={`hub-summary-stat ${key}`}>
          <span>{label}</span><strong>{counts[key] || 0}</strong><small>个文件</small>
        </div>)}
      </div>
      <div className="hub-section-title"><b>按文件类别统计</b><span>包含未变化文件</span></div>
      {categories.length ? <Table size="small" rowKey="key" pagination={false} dataSource={categories}
        columns={[
          { title: '文件类别', render: (_, row) => hubCategoryLabel(row.key) },
          ...Object.entries(HUB_FILE_STATUS).map(([key, label]) => ({ title: label, dataIndex: key, render: (value) => value || 0 })),
        ]} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无分类统计" />}
      <div className="hub-affected-categories"><span>受影响类别：</span>{affected.length
        ? affected.map((category) => <Tag key={category}>{hubCategoryLabel(category)}</Tag>) : '无'}</div>
    </>}
    <div className="hub-section-title"><b>版本关联</b><span>当前版本与上一版本</span></div>
    <div className="hub-version-identities">
      <VersionAssociation title="当前版本" reference={release} />
      <VersionAssociation title="上一版本" reference={release.previous}
        navigateLabel="跳转查看上一版本" onNavigate={onNavigateRelease}
        loading={jumpingReleaseId === release.previous?.release_id} />
    </div>
  </div>;
}

function VersionIterations({ release }) {
  const commits = hubIterationCommits(release);
  const rangeText = hubIterationRangeText(release);
  return <div className="hub-detail-tab hub-iterations-tab">
    <Alert className="hub-iterations-notice" type="info" showIcon
      message="当前版本较上一个版本之间的迭代记录"
      description={rangeText} />
    {commits.length ? (
      <div className="hub-iterations-timeline">
        <div className="hub-section-title">
          <b>迭代 Git Commit 时间线</b>
          <span>共 {commits.length} 条记录</span>
        </div>
        <Timeline items={commits.map((item, idx) => ({
          key: `${item.commit || 'commit'}-${idx}`,
          dot: <GitCommitHorizontal size={15} className="hub-commit-dot" />,
          children: (
            <div className="hub-commit-card">
              <div className="hub-commit-head">
                {item.version_label && <Tag color="blue">{item.version_label}</Tag>}
                {item.source && <Tag>{hubCommitSourceLabel(item.source)}</Tag>}
                <Typography.Text code className="hub-commit-sha">{String(item.commit || '').slice(0, 8) || '—'}</Typography.Text>
                <span className="hub-commit-meta">
                  {item.author || '未知作者'} · {formatHubDateTime(item.committed_at)}
                </span>
              </div>
              <div className="hub-commit-message">{item.message || '（无提交说明）'}</div>
            </div>
          ),
        }))} />
      </div>
    ) : (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="当前版本暂无迭代 Git Commit 记录（可能是历史旧版本、外部导入，或与上一正式版基于同一提交发布）" />
    )}
  </div>;
}

function FileList({ page, selectedPath, onSelect, emptyText, onLoadMore, loadingRef }) {
  return <div className="hub-file-list" onScroll={(event) => {
    if (onLoadMore && shouldLoadHubPageOnScroll(event.currentTarget, page, loadingRef?.current)) {
      void onLoadMore();
    }
  }}>
    {page.items.length ? page.items.map((row) => <button type="button" key={row.path}
      className={`hub-file-row ${selectedPath === row.path ? 'selected' : ''}`}
      aria-pressed={selectedPath === row.path} onClick={() => onSelect(row)}>
      <span className="hub-file-row-head"><Tag color={STATUS_COLOR[row.status]}>{hubStatusLabel(row.status)}</Tag>
        <span>{row.path.split('/').pop()}</span></span>
      <Tooltip title={row.path}><span className="hub-file-path">{row.path}</span></Tooltip>
      <small>{hubCategoryLabel(row.category)} · {formatHubBytes(row.after?.size ?? row.before?.size)}{row.is_text ? ' · 文本' : ' · 二进制'}</small>
    </button>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText} />}
  </div>;
}

function DiffSide({ title, side }) {
  return <section className="hub-diff-side">
    <header><b>{title}</b><span>{formatHubBytes(side?.size)}</span></header>
    {side?.available && typeof side.content === 'string'
      ? <pre className="hub-diff-single-text">{side.content}</pre>
      : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={hubFileUnavailableText(side?.reason)} />}
  </section>;
}

function ChangeDiff({ diff, release }) {
  if (!diff) return null;
  const beforeText = diff.before?.available && typeof diff.before.content === 'string';
  const afterText = diff.after?.available && typeof diff.after.content === 'string';
  return <div className="hub-package-diff-view">
    {diff.diff?.truncated && <Alert type="warning" showIcon message="统一差异文本已被服务端截断；下方展示接口提供的可读正文，完整内容请下载文件。" />}
    {beforeText && afterText ? <>
      <div className="hub-diff-version-head"><span>上一版本 · {release.previous_version || release.previous_release_id || '无'}</span>
        <span>当前版本 · {release.version || release.release_id}</span></div>
      <ReadonlyPackageDiff left={diff.before.content} right={diff.after.content} status={diff.status}
        leftBytes={diff.before.size} rightBytes={diff.after.size} />
    </> : <div className={`hub-diff-sides ${diff.before && diff.after ? '' : 'single'}`}>
      {diff.before && <DiffSide title={`上一版本 · ${release.previous_version || release.previous_release_id || '无'}`} side={diff.before} />}
      {diff.after && <DiffSide title={`当前版本 · ${release.version || release.release_id}`} side={diff.after} />}
      {!diff.before && !diff.after && <Empty description="该文件没有可展示的版本正文" />}
    </div>}
  </div>;
}

export default function HubPackageVersionDetails({ packageItem, release, onDownloadZip, zipLoading, zipError, onBack,
  onNavigateRelease, jumpingReleaseId, onRetrySummary, retryingSummary, retrySummaryError }) {
  const { api } = useApp();
  const packageId = packageItem.ontology_id;
  const releaseId = release.release_id;
  const [tab, setTab] = useState('overview');
  const [changes, setChanges] = useState(emptyHubPage);
  const [changesLoading, setChangesLoading] = useState(false);
  const [changesError, setChangesError] = useState(null);
  const [changeStatus, setChangeStatus] = useState('');
  const [changeCategory, setChangeCategory] = useState('');
  const [changeSearch, setChangeSearch] = useState('');
  const [changeQuery, setChangeQuery] = useState('');
  const [selectedChange, setSelectedChange] = useState(null);
  const [diff, setDiff] = useState(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState(null);
  const [changeDownload, setChangeDownload] = useState({ path: '', loading: false, error: null });
  const [releaseFiles, setReleaseFiles] = useState(emptyHubPage);
  const [releaseFilesLoading, setReleaseFilesLoading] = useState(false);
  const [releaseFilesError, setReleaseFilesError] = useState(null);
  const [releaseCategory, setReleaseCategory] = useState('');
  const [releaseSearch, setReleaseSearch] = useState('');
  const [releaseQuery, setReleaseQuery] = useState('');
  const [selectedReleaseFile, setSelectedReleaseFile] = useState(null);
  const [preview, setPreview] = useState('');
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState(null);
  const [fileDownload, setFileDownload] = useState({ path: '', loading: false, error: null });
  const changesRequest = useRef(createLatestRequest());
  const diffRequest = useRef(createLatestRequest());
  const changeDownloadRequest = useRef(createLatestRequest());
  const releaseFilesRequest = useRef(createLatestRequest());
  const previewRequest = useRef(createLatestRequest());
  const fileDownloadRequest = useRef(createLatestRequest());
  const changesLoadingRef = useRef(false);
  const releaseFilesLoadingRef = useRef(false);
  const changeSearchDebounce = useRef(debounceValue((value) => setChangeQuery(value), 200));
  const releaseSearchDebounce = useRef(debounceValue((value) => setReleaseQuery(value), 200));

  const loadChanges = useCallback((offset = 0, append = false) => {
    changesLoadingRef.current = true;
    setChangesLoading(true);
    setChangesError(null);
    if (!append) setChanges(emptyHubPage());
    return changesRequest.current.run(
      () => api.hubPackageChangeFiles(packageId, releaseId, {
        offset, limit: 20, status: changeStatus || undefined, category: changeCategory || undefined,
        query: changeQuery || undefined,
      }),
      {
        success: (data) => setChanges((current) => append ? mergeHubPage(current, data, (item) => item.path) : normalizeHubPage(data)),
        failure: setChangesError,
        settled: () => {
          changesLoadingRef.current = false;
          setChangesLoading(false);
        },
      },
    );
  }, [api, packageId, releaseId, changeStatus, changeCategory, changeQuery]);

  const openDiff = useCallback((row) => {
    changeDownloadRequest.current.invalidate();
    setChangeDownload({ path: '', loading: false, error: null });
    setSelectedChange(row);
    setDiff(null);
    setDiffError(null);
    setDiffLoading(true);
    return diffRequest.current.run(() => api.hubPackageChangeFile(packageId, releaseId, row.path), {
      success: setDiff,
      failure: setDiffError,
      settled: () => setDiffLoading(false),
    });
  }, [api, packageId, releaseId]);

  const downloadCurrentChange = useCallback((row) => {
    if (!row?.after) return Promise.resolve();
    setChangeDownload({ path: row.path, loading: true, error: null });
    return changeDownloadRequest.current.run(() => api.downloadHubPackageFile(packageId, releaseId, row.path), {
      success: () => {},
      failure: (error) => setChangeDownload({ path: row.path, loading: false, error }),
      settled: () => setChangeDownload((current) => current.path === row.path ? { ...current, loading: false } : current),
    });
  }, [api, packageId, releaseId]);

  useEffect(() => {
    if (tab !== 'changes') return undefined;
    setSelectedChange(null);
    setDiff(null);
    setDiffError(null);
    setDiffLoading(false);
    setChangeDownload({ path: '', loading: false, error: null });
    void loadChanges();
    return () => {
      changesLoadingRef.current = false;
      changesRequest.current.invalidate();
      diffRequest.current.invalidate();
      changeDownloadRequest.current.invalidate();
    };
  }, [tab, loadChanges]);

  const loadReleaseFiles = useCallback((offset = 0, append = false) => {
    releaseFilesLoadingRef.current = true;
    setReleaseFilesLoading(true);
    setReleaseFilesError(null);
    if (!append) setReleaseFiles(emptyHubPage());
    return releaseFilesRequest.current.run(
      () => api.hubPackageReleaseFiles(packageId, releaseId, {
        offset, limit: 20, category: releaseCategory || undefined, query: releaseQuery || undefined,
      }),
      {
        success: (data) => setReleaseFiles((current) => append ? mergeHubPage(current, data, (item) => item.path) : normalizeHubPage(data)),
        failure: setReleaseFilesError,
        settled: () => {
          releaseFilesLoadingRef.current = false;
          setReleaseFilesLoading(false);
        },
      },
    );
  }, [api, packageId, releaseId, releaseCategory, releaseQuery]);

  const openReleaseFile = useCallback((row) => {
    fileDownloadRequest.current.invalidate();
    setFileDownload({ path: '', loading: false, error: null });
    setSelectedReleaseFile(row);
    setPreview('');
    setPreviewError(null);
    if (!canPreviewHubFile(row)) {
      previewRequest.current.invalidate();
      setPreviewLoading(false);
      return Promise.resolve();
    }
    setPreviewLoading(true);
    return previewRequest.current.run(() => api.readHubPackageFile(packageId, releaseId, row.path), {
      success: setPreview,
      failure: setPreviewError,
      settled: () => setPreviewLoading(false),
    });
  }, [api, packageId, releaseId]);

  const downloadReleaseFile = useCallback((row) => {
    if (!row?.after) return Promise.resolve();
    setFileDownload({ path: row.path, loading: true, error: null });
    return fileDownloadRequest.current.run(() => api.downloadHubPackageFile(packageId, releaseId, row.path), {
      success: () => {},
      failure: (error) => setFileDownload({ path: row.path, loading: false, error }),
      settled: () => setFileDownload((current) => current.path === row.path ? { ...current, loading: false } : current),
    });
  }, [api, packageId, releaseId]);

  useEffect(() => {
    if (tab !== 'contents') return undefined;
    setSelectedReleaseFile(null);
    setPreview('');
    setPreviewError(null);
    setPreviewLoading(false);
    setFileDownload({ path: '', loading: false, error: null });
    void loadReleaseFiles();
    return () => {
      releaseFilesLoadingRef.current = false;
      releaseFilesRequest.current.invalidate();
      previewRequest.current.invalidate();
      fileDownloadRequest.current.invalidate();
    };
  }, [tab, loadReleaseFiles]);

  useEffect(() => () => {
    changeSearchDebounce.current.cancel();
    releaseSearchDebounce.current.cancel();
    changesLoadingRef.current = false;
    releaseFilesLoadingRef.current = false;
    changesRequest.current.invalidate();
    diffRequest.current.invalidate();
    changeDownloadRequest.current.invalidate();
    releaseFilesRequest.current.invalidate();
    previewRequest.current.invalidate();
    fileDownloadRequest.current.invalidate();
  }, []);

  const changesView = <div className="hub-detail-tab hub-file-browser">
    <div className="hub-file-filters">
      <Select aria-label="变化状态" value={changeStatus} onChange={setChangeStatus} options={STATUS_OPTIONS} />
      <Select aria-label="变化类别" value={changeCategory} onChange={setChangeCategory} options={CATEGORY_OPTIONS} />
      <Input className="hub-file-search" aria-label="搜索变化文件" allowClear prefix={<Search size={14} />}
        placeholder="搜索文件路径" value={changeSearch} onChange={(event) => {
          const value = event.target.value;
          setChangeSearch(value);
          changeSearchDebounce.current.schedule(value.trim());
        }} />
      <span>共 {changes.total} 个变化文件</span>
    </div>
    <RequestError title="变化文件加载失败" error={changesError}
      onRetry={() => loadChanges(changes.items.length && changes.next_offset != null ? changes.next_offset : 0, changes.items.length > 0 && changes.next_offset != null)} />
    <div className="hub-file-workspace">
      <aside className="hub-file-sidebar">
        <Spin spinning={changesLoading && !changes.items.length}>
          <FileList page={changes} selectedPath={selectedChange?.path} onSelect={openDiff}
            emptyText={changeQuery || changeStatus || changeCategory ? '没有符合搜索或筛选条件的变化文件' : '当前版本没有文件变化'}
            onLoadMore={() => loadChanges(changes.next_offset, true)} loadingRef={changesLoadingRef} />
        </Spin>
      </aside>
      <section className={`hub-file-detail ${diff ? 'has-diff' : ''}`}>
        {selectedChange ? <>
          <div className="hub-file-detail-head">
            <Tooltip title={selectedChange.path}><b>{selectedChange.path}</b></Tooltip>
            {selectedChange.after
              ? <Button size="small" icon={<Download size={14} />} loading={changeDownload.loading && changeDownload.path === selectedChange.path}
                onClick={() => downloadCurrentChange(selectedChange)}>下载当前完整文件</Button>
              : <Typography.Text type="secondary">文件已删除，无当前文件可下载</Typography.Text>}
          </div>
          {changeDownload.path === selectedChange.path && changeDownload.error && <Alert type="error" showIcon
            message="完整文件下载失败" description={hubMetadataError(changeDownload.error)} />}
          {diffLoading && <div className="hub-detail-loading"><Spin tip="正在加载文件差异" /></div>}
          <RequestError title="文件差异加载失败" error={diffError} onRetry={() => openDiff(selectedChange)} />
          {!diffLoading && diff && <ChangeDiff diff={diff} release={release} />}
        </> : <Empty description="从左侧选择文件查看只读差异" />}
      </section>
    </div>
  </div>;

  const previewUnavailable = selectedReleaseFile && !canPreviewHubFile(selectedReleaseFile);
  const contentsView = <div className="hub-detail-tab hub-file-browser">
    <div className="hub-file-filters">
      <Select aria-label="完整包文件类别" value={releaseCategory} onChange={setReleaseCategory} options={CATEGORY_OPTIONS} />
      <Input className="hub-file-search" aria-label="搜索完整包文件" allowClear prefix={<Search size={14} />}
        placeholder="搜索文件路径" value={releaseSearch} onChange={(event) => {
          const value = event.target.value;
          setReleaseSearch(value);
          releaseSearchDebounce.current.schedule(value.trim());
        }} />
      <span>完整文件树包含未变化文件，共 {releaseFiles.total} 个文件</span>
    </div>
    <RequestError title="完整文件树加载失败" error={releaseFilesError}
      onRetry={() => loadReleaseFiles(releaseFiles.items.length && releaseFiles.next_offset != null ? releaseFiles.next_offset : 0, releaseFiles.items.length > 0 && releaseFiles.next_offset != null)} />
    <div className="hub-file-workspace">
      <aside className="hub-file-sidebar">
        <Spin spinning={releaseFilesLoading && !releaseFiles.items.length}>
          <FileList page={releaseFiles} selectedPath={selectedReleaseFile?.path} onSelect={openReleaseFile}
            emptyText={releaseQuery || releaseCategory ? '没有符合搜索或筛选条件的文件' : '当前版本没有可展示的文件'}
            onLoadMore={() => loadReleaseFiles(releaseFiles.next_offset, true)} loadingRef={releaseFilesLoadingRef} />
        </Spin>
      </aside>
      <section className="hub-file-detail">
        {selectedReleaseFile ? <>
          <div className="hub-file-detail-head">
            <Tooltip title={selectedReleaseFile.path}><b>{selectedReleaseFile.path}</b></Tooltip>
            <Button size="small" icon={<Download size={14} />} loading={fileDownload.loading && fileDownload.path === selectedReleaseFile.path}
              onClick={() => downloadReleaseFile(selectedReleaseFile)}>下载完整文件</Button>
          </div>
          {fileDownload.path === selectedReleaseFile.path && fileDownload.error && <Alert type="error" showIcon
            message="完整文件下载失败" description={hubMetadataError(fileDownload.error)} />}
          <div className="hub-preview-meta">{formatHubBytes(selectedReleaseFile.after?.size)} · 只读预览，不会触发导入或发布</div>
          {previewUnavailable && <Alert type="info" showIcon
            message={selectedReleaseFile.is_text ? `文本超过 ${formatHubBytes(HUB_PREVIEW_LIMIT)}，不提供正文预览` : '二进制文件不提供文本预览'}
            description="请使用上方“下载完整文件”查看原始内容。" />}
          {previewLoading && <div className="hub-detail-loading"><Spin tip="正在加载完整文本" /></div>}
          <RequestError title="文件正文加载失败" error={previewError} onRetry={() => openReleaseFile(selectedReleaseFile)} />
          {!previewLoading && !previewError && !previewUnavailable && (preview
            ? <pre className="hub-raw-preview">{preview}</pre>
            : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="空文件" />)}
        </> : <Empty description="从左侧选择文件；小文本可预览，所有当前文件均可下载" />}
      </section>
    </div>
  </div>;

  return <>
    <section className="hub-package-details-panel">
    <div className="hub-detail-title">
      <Button className="hub-mobile-back" type="text" size="small" icon={<ArrowLeft size={14} />} onClick={onBack}>版本</Button>
      <div><b>{release.name || packageItem.name} · {release.version || releaseId}</b>
        <span>{formatHubDateTime(hubReleaseTimeValue(release))} · {hubReleasePublisher(release)}</span></div>
      <div className="hub-detail-actions">
        <Button type="primary" icon={<Download size={15} />} loading={zipLoading} onClick={() => onDownloadZip(release)}>下载完整 ZIP</Button>
      </div>
    </div>
    {zipError && <Alert className="hub-inline-alert" type="error" showIcon message="ZIP 下载失败"
      description={hubMetadataError(zipError)} action={<Button size="small" onClick={() => onDownloadZip(release)}>重试</Button>} />}
    <Tabs activeKey={tab} onChange={setTab} items={[
      { key: 'overview', label: '变更总览', children: <VersionOverview release={release}
        onNavigateRelease={onNavigateRelease} jumpingReleaseId={jumpingReleaseId}
        onRetrySummary={onRetrySummary} retryingSummary={retryingSummary} retrySummaryError={retrySummaryError} /> },
      { key: 'changes', label: '文件变化', children: changesView },
      { key: 'iterations', label: '迭代记录', children: <VersionIterations release={release} /> },
      { key: 'contents', label: '完整包内容', children: contentsView },
    ]} />
    </section>
  </>;
}
