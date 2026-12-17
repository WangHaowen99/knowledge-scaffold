import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Empty, Input, Modal, Spin, Table, Tooltip, Typography, message } from 'antd';
import { ArrowLeft, Code2, Download } from 'lucide-react';
import { useApp } from '../../app/context.js';
import { navigate, pagePath } from '../../app/router.js';
import { createLatestRequest } from '../../lib/latestRequest.js';
import {
  buildHubImportBody,
  emptyHubPage,
  formatHubDateTime,
  hubChangeTypeLabel,
  hubMetadataError,
  hubPackageTimeValue,
  hubPackageVersion,
  hubReleasePublisher,
  hubReleaseSummary,
  hubReleaseTimeValue,
  hubSourceLabel,
  mergeHubPage,
  normalizeHubPage,
  shouldLoadHubPageOnScroll,
} from '../../lib/hubPackageMetadataView.js';
import HubPackageCurlDialog from './HubPackageCurlDialog.jsx';
import HubPackageVersionDetails from './HubPackageVersionDetails.jsx';
import './HubPackagesDialog.css';

export default function HubImportModal({ open, onClose, onImported }) {
  const { api } = useApp();
  const [packages, setPackages] = useState(emptyHubPage);
  const [packagesLoading, setPackagesLoading] = useState(false);
  const [packagesError, setPackagesError] = useState(null);
  const [versions, setVersions] = useState(emptyHubPage);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [versionsError, setVersionsError] = useState(null);
  const [selected, setSelected] = useState(null);
  const [release, setRelease] = useState(null);
  const [name, setName] = useState('');
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState(null);
  const [mobileStep, setMobileStep] = useState('packages');
  const [zipBusy, setZipBusy] = useState('');
  const [zipError, setZipError] = useState(null);
  const [curlOpen, setCurlOpen] = useState(false);
  const [jumpingRelease, setJumpingRelease] = useState('');
  const [retryingSummary, setRetryingSummary] = useState('');
  const [retrySummaryError, setRetrySummaryError] = useState(null);
  const packagesRequest = useRef(createLatestRequest());
  const versionsRequest = useRef(createLatestRequest());
  const zipRequest = useRef(createLatestRequest());
  const jumpRequest = useRef(createLatestRequest());
  const packagesLoadingRef = useRef(false);
  const versionsLoadingRef = useRef(false);

  const loadPackages = useCallback((offset = 0, append = false) => {
    packagesLoadingRef.current = true;
    setPackagesLoading(true);
    setPackagesError(null);
    if (!append) setPackages(emptyHubPage());
    return packagesRequest.current.run(() => api.hubPackages(offset, 20), {
      success: (data) => setPackages((current) => append
        ? mergeHubPage(current, data, (item) => item.ontology_id) : normalizeHubPage(data)),
      failure: setPackagesError,
      settled: () => {
        packagesLoadingRef.current = false;
        setPackagesLoading(false);
      },
    });
  }, [api]);

  const loadVersions = useCallback((packageId, offset = 0, append = false) => {
    versionsLoadingRef.current = true;
    setVersionsLoading(true);
    setVersionsError(null);
    if (!append) setVersions(emptyHubPage());
    return versionsRequest.current.run(() => api.hubPackageChanges(packageId, { offset, limit: 20 }), {
      success: (data) => setVersions((current) => append
        ? mergeHubPage(current, data, (item) => item.release_id) : normalizeHubPage(data)),
      failure: setVersionsError,
      settled: () => {
        versionsLoadingRef.current = false;
        setVersionsLoading(false);
      },
    });
  }, [api]);

  useEffect(() => {
    packagesRequest.current.invalidate();
    versionsRequest.current.invalidate();
    zipRequest.current.invalidate();
    jumpRequest.current.invalidate();
    packagesLoadingRef.current = false;
    versionsLoadingRef.current = false;
    if (!open) return undefined;
    setPackages(emptyHubPage());
    setVersions(emptyHubPage());
    setSelected(null);
    setRelease(null);
    setName('');
    setImporting(false);
    setImportError(null);
    setPackagesError(null);
    setVersionsError(null);
    setZipBusy('');
    setZipError(null);
    setCurlOpen(false);
    setJumpingRelease('');
    setRetryingSummary('');
    setRetrySummaryError(null);
    setMobileStep('packages');
    void loadPackages();
    return () => {
      packagesRequest.current.invalidate();
      versionsRequest.current.invalidate();
      zipRequest.current.invalidate();
      jumpRequest.current.invalidate();
    };
  }, [open, loadPackages]);

  useEffect(() => {
    versionsRequest.current.invalidate();
    zipRequest.current.invalidate();
    jumpRequest.current.invalidate();
    versionsLoadingRef.current = false;
    setJumpingRelease('');
    setRelease(null);
    setVersions(emptyHubPage());
    setVersionsError(null);
    setZipBusy('');
    setZipError(null);
    if (!open || !selected?.ontology_id) return undefined;
    void loadVersions(selected.ontology_id);
    return () => {
      versionsRequest.current.invalidate();
      zipRequest.current.invalidate();
      jumpRequest.current.invalidate();
    };
  }, [open, selected?.ontology_id, loadVersions]);

  // Keep at least three versions available without recreating the removed footer pager.
  useEffect(() => {
    if (!open || !selected?.ontology_id || versionsLoadingRef.current || versionsError
        || versions.next_offset == null || versions.items.length >= 3) return;
    void loadVersions(selected.ontology_id, versions.next_offset, true);
  }, [open, selected?.ontology_id, versions, versionsError, loadVersions]);

  const selectPackage = (item) => {
    if (importing) return;
    if (item.ontology_id === selected?.ontology_id) {
      setMobileStep('versions');
      return;
    }
    zipRequest.current.invalidate();
    setSelected(item);
    setRelease(null);
    setName('');
    setImportError(null);
    setMobileStep('versions');
  };

  const selectRelease = (item) => {
    if (importing) return;
    zipRequest.current.invalidate();
    jumpRequest.current.invalidate();
    setJumpingRelease('');
    setZipBusy('');
    setZipError(null);
    setRelease(item);
    setRetrySummaryError(null);
    setImportError(null);
    setMobileStep('details');
  };

  const patchReleaseSummary = useCallback((releaseId, patch) => {
    setRelease((current) => (current?.release_id === releaseId ? { ...current, ...patch } : current));
    setVersions((current) => ({
      ...current,
      items: current.items.map((row) => (row.release_id === releaseId ? { ...row, ...patch } : row)),
    }));
  }, []);

  const retrySummary = useCallback(async (item) => {
    const pkgId = selected?.ontology_id;
    const relId = item?.release_id;
    if (!pkgId || !relId || retryingSummary) return;
    setRetryingSummary(relId);
    setRetrySummaryError(null);
    try {
      await api.retryHubPackageSummary(pkgId, relId);
      patchReleaseSummary(relId, { summary_status: 'pending', summary_source: 'ai', summary_text: '' });
      message.success('已重新提交 AI 变更摘要生成任务');
    } catch (error) {
      setRetrySummaryError(error);
      message.error(hubMetadataError(error));
    } finally {
      setRetryingSummary('');
    }
  }, [api, selected?.ontology_id, retryingSummary, patchReleaseSummary]);

  // 当前选中的版本摘要处于「待生成中」时，温和轮询直至回填完成或失败
  useEffect(() => {
    const pkgId = selected?.ontology_id;
    const relId = release?.release_id;
    if (!open || !pkgId || !relId || release?.summary_status !== 'pending') return undefined;
    let alive = true;
    const timer = setInterval(() => {
      api.hubPackageChange(pkgId, relId).then((fresh) => {
        if (!alive || !fresh) return;
        patchReleaseSummary(relId, {
          summary_text: fresh.summary_text,
          summary_source: fresh.summary_source,
          summary_status: fresh.summary_status,
        });
      }).catch(() => {});
    }, 5000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [open, api, selected?.ontology_id, release?.release_id, release?.summary_status, patchReleaseSummary]);

  const downloadZip = useCallback((item) => {
    if (!selected?.ontology_id || !item?.release_id) return Promise.resolve();
    setZipBusy(item.release_id);
    setZipError(null);
    return zipRequest.current.run(() => api.downloadHubPackageRelease(selected.ontology_id, item.release_id), {
      success: () => {},
      failure: (error) => setZipError({ releaseId: item.release_id, error }),
      settled: () => setZipBusy(''),
    });
  }, [api, selected?.ontology_id]);

  const importPackage = async () => {
    const body = buildHubImportBody(selected, release, name);
    if (!body || importing) return;
    setImporting(true);
    setImportError(null);
    try {
      const result = await api.importHubPackage(body);
      message.success('已导入，可继续建模');
      onClose();
      if (onImported) await onImported(result);
      else navigate(pagePath(result.landing_page || 'wb-l2', result.id));
    } catch (error) {
      setImportError(error);
    } finally {
      setImporting(false);
    }
  };

  const packageId = selected?.ontology_id;
  const navigateRelease = (reference) => {
    const targetId = reference?.release_id;
    if (!targetId || !packageId || importing) return;
    const loaded = versions.items.find((item) => item.release_id === targetId);
    if (loaded) {
      selectRelease(loaded);
      return;
    }
    setJumpingRelease(targetId);
    setVersionsError(null);
    void jumpRequest.current.run(() => api.hubPackageChange(packageId, targetId), {
      success: selectRelease,
      failure: (error) => {
        setVersionsError(error);
        message.error(hubMetadataError(error));
      },
      settled: () => setJumpingRelease(''),
    });
  };
  const versionColumns = [
    { title: '版本', dataIndex: 'version', width: 100, fixed: 'left',
      render: (value, row) => <Typography.Text strong ellipsis>{value || row.release_id}</Typography.Text> },
    { title: '发布时间', width: 138, render: (_, row) => formatHubDateTime(hubReleaseTimeValue(row)) },
    { title: '发布人', width: 110, render: (_, row) => <Typography.Text ellipsis>{hubReleasePublisher(row)}</Typography.Text> },
    { title: '来源 / 变更类型', width: 150, render: (_, row) => <div>
      <div>{hubSourceLabel(row.source_service)}</div>
      <Typography.Text type="secondary" style={{ fontSize: 11 }}>{hubChangeTypeLabel(row.change_type)}</Typography.Text>
    </div> },
    { title: '变更摘要', width: 250, render: (_, row) => {
      const summary = hubReleaseSummary(row);
      return <Tooltip title={<div className="hub-version-summary-tooltip">{summary}</div>}>
        <span className="hub-version-summary">{summary}</span>
      </Tooltip>;
    } },
    { title: '操作', width: 100, fixed: 'right', render: (_, row) => <Tooltip title="只下载固定版本，不会导入或发布">
      <Button type="link" size="small" icon={<Download size={14} />}
        loading={zipBusy === row.release_id} onClick={(event) => { event.stopPropagation(); void downloadZip(row); }}>ZIP</Button>
    </Tooltip> },
  ];

  return <>
    <Modal className="hub-packages-modal" title={<div className="hub-modal-title">
      <span>导入已发布知识包</span>
      <Button className="hub-modal-query" type="primary" size="small" icon={<Code2 size={14} />} disabled={importing}
        onClick={() => setCurlOpen(true)}>查询接口调用</Button>
    </div>} open={open}
    onCancel={() => { if (!importing) onClose(); }} width="98vw" style={{ top: 24, maxWidth: 1760 }}
    zIndex={1000} destroyOnHidden keyboard={!importing} maskClosable={!importing}
    footer={<div className="hub-dialog-footer">
      <div className="hub-footer-selection">
        <span>已选包：<b>{selected?.name || '未选择'}</b>；版本：<b>{release?.version || '未选择'}</b></span>
        <span>选择固定版本创建新的建模项目，导入不会修改 Hub 原版本。</span>
        {importError && <Alert type="error" showIcon message="导入失败" description={importError.message} />}
      </div>
      <Input className="hub-footer-name" aria-label="新建模项目名称" placeholder="新建模项目名称"
        value={name} maxLength={128} disabled={importing} onChange={(event) => setName(event.target.value)} />
      <div className="hub-footer-actions"><Button disabled={importing} onClick={onClose}>关闭</Button>
        <Button type="primary" loading={importing} disabled={!release || !name.trim()} onClick={importPackage}>导入并继续建模</Button></div>
    </div>}>
    <div className="hub-packages-body">
      <div className="hub-package-browser" data-mobile-step={mobileStep}>
        <aside className="hub-package-list-panel">
          <div className="hub-panel-heading"><b>当前用户的已发布知识包</b><small>{packages.total} 个</small></div>
          {packagesError && <Alert className="hub-inline-alert" type="error" showIcon message="知识包列表加载失败"
            description={hubMetadataError(packagesError)}
            action={<Button size="small" onClick={() => loadPackages(packages.items.length && packages.next_offset != null ? packages.next_offset : 0, packages.items.length > 0 && packages.next_offset != null)}>重试</Button>} />}
          <div className="hub-package-list" onScroll={(event) => {
            if (shouldLoadHubPageOnScroll(event.currentTarget, packages, packagesLoadingRef.current)) {
              void loadPackages(packages.next_offset, true);
            }
          }}>
            <Spin spinning={packagesLoading && !packages.items.length}>
              {packages.items.length ? packages.items.map((item) => <button type="button" key={item.ontology_id}
                className={`hub-package-item ${selected?.ontology_id === item.ontology_id ? 'selected' : ''}`}
                disabled={importing} onClick={() => selectPackage(item)}>
                <span className="hub-package-item-name">{item.name || item.ontology_id}</span>
                <span className="hub-package-item-meta"><span>最新：{hubPackageVersion(item)}</span>
                  <span>最近发布：{formatHubDateTime(hubPackageTimeValue(item))}</span></span>
                <span className="hub-package-item-id">ID：{item.ontology_id}</span>
              </button>) : !packagesLoading && !packagesError && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="当前账号暂无已获授权的知识包（包括共享包）" />}
            </Spin>
          </div>
        </aside>
        <main className="hub-package-right">
          <section className="hub-package-versions-panel">
            <div className="hub-panel-heading">
              <Button className="hub-mobile-back" type="text" size="small" icon={<ArrowLeft size={14} />}
                onClick={() => setMobileStep('packages')}>知识包</Button>
              <b>{selected ? `${selected.name || packageId} · 正式版本` : '正式版本'}</b><small>{selected ? `${versions.total} 个` : ''}</small>
            </div>
            {versionsError && <Alert className="hub-inline-alert" type="error" showIcon message="版本列表或摘要加载失败"
              description={hubMetadataError(versionsError)}
              action={<Button size="small" onClick={() => loadVersions(packageId, versions.items.length && versions.next_offset != null ? versions.next_offset : 0, versions.items.length > 0 && versions.next_offset != null)}>重试</Button>} />}
            {zipError && <Alert className="hub-inline-alert" type="error" showIcon message="ZIP 下载失败"
              description={hubMetadataError(zipError.error)} action={<Button size="small" onClick={() => {
                const item = versions.items.find((row) => row.release_id === zipError.releaseId) || release;
                if (item) void downloadZip(item);
              }}>重试</Button>} />}
            <div className="hub-version-table-wrap" onScrollCapture={(event) => {
              const target = event.target;
              if (!target.classList?.contains('ant-table-body')) return;
              if (shouldLoadHubPageOnScroll(target, versions, versionsLoadingRef.current)) {
                void loadVersions(packageId, versions.next_offset, true);
              }
            }}>
              {selected ? <Table size="small" rowKey="release_id" dataSource={versions.items} columns={versionColumns}
                loading={versionsLoading && !versions.items.length} pagination={false} scroll={{ x: 988, y: 168 }}
                rowSelection={{ type: 'radio', selectedRowKeys: release ? [release.release_id] : [],
                  onSelect: selectRelease, getCheckboxProps: () => ({ disabled: importing }) }}
                onRow={(row) => ({ onClick: () => selectRelease(row) })}
                locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description={versionsLoading ? '正在加载版本' : '该知识包暂无正式版本'} /> }} />
                : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="先从左侧选择知识包" />}
            </div>
          </section>
          {release && selected ? <HubPackageVersionDetails key={`${packageId}:${release.release_id}`}
            packageItem={selected} release={release} onDownloadZip={downloadZip} onBack={() => setMobileStep('versions')}
            zipLoading={zipBusy === release.release_id}
            zipError={zipError?.releaseId === release.release_id ? zipError.error : null}
            onNavigateRelease={navigateRelease} jumpingReleaseId={jumpingRelease}
            onRetrySummary={retrySummary}
            retryingSummary={retryingSummary === release.release_id}
            retrySummaryError={retrySummaryError} />
            : <section className="hub-package-details-panel">
              <div className="hub-panel-heading">
                <Button className="hub-mobile-back" type="text" size="small" icon={<ArrowLeft size={14} />}
                  onClick={() => setMobileStep('versions')}>版本</Button><b>版本详情</b>
              </div>
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="选择版本后查看变更与完整包内容" />
            </section>}
        </main>
      </div>
    </div>
    </Modal>
    <HubPackageCurlDialog open={open && curlOpen} packageItem={selected} release={release} onClose={() => setCurlOpen(false)} />
  </>;
}
