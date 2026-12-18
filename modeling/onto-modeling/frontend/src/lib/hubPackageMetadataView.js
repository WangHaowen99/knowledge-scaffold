export const HUB_PAGE_SIZE = 20;
export const HUB_PREVIEW_LIMIT = 1024 * 1024;

export const HUB_FILE_STATUS = {
  added: '新增', deleted: '删除', modified: '修改', unchanged: '未变化',
};

export const HUB_FILE_CATEGORY = {
  objects: '对象', operations: '操作', solver: '求解器', rules: '规则', metrics: '指标',
  scripts: '脚本', mappings: '数据映射', manifest: '包清单', index: '索引', other: '其他',
};

export function emptyHubPage(limit = HUB_PAGE_SIZE) {
  return { items: [], total: 0, offset: 0, limit, next_offset: null };
}

export function normalizeHubPage(value, limit = HUB_PAGE_SIZE) {
  const items = Array.isArray(value?.items) ? value.items : [];
  return {
    items,
    total: Number(value?.total ?? items.length),
    offset: Number(value?.offset ?? 0),
    limit: Number(value?.limit ?? limit),
    next_offset: value?.next_offset ?? null,
  };
}

// 服务端可能因摘要大小返回短页；只能信任 next_offset，并在追加时按资源 ID 去重。
export function mergeHubPage(current, incoming, keyOf = (item) => item.ontology_id || item.release_id || item.path) {
  const page = normalizeHubPage(incoming, current?.limit || HUB_PAGE_SIZE);
  const seen = new Set();
  const items = [...(current?.items || []), ...page.items].filter((item) => {
    const key = keyOf(item);
    if (!key) return true;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return { ...page, items };
}

export function shouldLoadHubPageOnScroll({ scrollTop, clientHeight, scrollHeight }, page, loading) {
  return !loading && page?.next_offset != null && scrollHeight > clientHeight
    && scrollTop + clientHeight >= scrollHeight - 24;
}

export function hubReleaseTimeValue(release) {
  return release?.published_at || release?.committed_at || release?.created_at || '';
}

export function formatHubDateTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  const pad = (part) => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function hubReleasePublisher(release) {
  const subject = release?.publisher?.sub;
  return typeof subject === 'string' && subject.trim() ? subject.trim() : '发布人未知';
}

export function hubReleaseSummary(release) {
  if (release?.summary_status === 'pending') return '待生成中';
  if (release?.summary_status === 'failed') return '生成失败，可重试';
  const summary = release?.summary_text;
  return typeof summary === 'string' && summary.trim() ? summary : '暂无摘要';
}

export function hubReleaseSummaryBadge(release) {
  const status = release?.summary_status || 'ready';
  const source = release?.summary_source || 'rule';
  if (status === 'pending') return { text: 'AI 摘要待生成中', color: 'processing' };
  if (status === 'failed') return { text: 'AI 摘要生成失败', color: 'error' };
  if (source === 'manual') return { text: '发布时手填', color: 'green' };
  if (source === 'ai') return { text: 'AI 生成', color: 'purple' };
  return { text: '根据版本文件差异生成', color: 'blue' };
}

export function hubPackageVersion(packageItem) {
  return packageItem?.latest_release_version || packageItem?.version || '暂无正式版本';
}

export function hubPackageTimeValue(packageItem) {
  return packageItem?.published_at || packageItem?.committed_at || packageItem?.created_at || '';
}

export function hubSourceLabel(value) {
  return { modeling: '建模服务', consumer: '消费服务', evaluation: '独立评测' }[value] || value || '来源未知';
}

export function hubChangeTypeLabel(value) {
  return {
    modeling_content: '建模内容', external_import: '外部导入', mapping_update: '映射更新',
  }[value] || value || '变更类型未知';
}

export function hubCategoryLabel(value) {
  return HUB_FILE_CATEGORY[value] || value || '未分类';
}

export function hubStatusLabel(value) {
  return HUB_FILE_STATUS[value] || value || '状态未知';
}

export function hubCommitSourceLabel(value) {
  return {
    assistant: '助手',
    agent: '助手',
    web: '网页',
    studio: 'Studio',
    mcp: 'MCP',
    autobuild: '自主构建',
    import: '导入',
    plugin: '系统',
    revert: '回退',
  }[value] || value || '其他';
}

export function hubIterationCommits(release) {
  return Array.isArray(release?.iteration_commits) ? release.iteration_commits : [];
}

export function hubIterationRangeText(release) {
  const current = release?.version || release?.release_id || '当前版本';
  const prev = release?.previous_version || release?.previous?.version || release?.previous_release_id || '';
  if (prev) {
    return `展示当前版本（${current}）较上一个版本（${prev}）之间的建模迭代 Git Commit 记录（按提交时间从新到旧）。`;
  }
  return `当前版本（${current}）为首个正式版本，展示截至本次发布前的建模迭代 Git Commit 记录（按提交时间从新到旧）。`;
}

export function formatHubBytes(value) {
  const bytes = Number(value);
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KiB', 'MiB', 'GiB'];
  let size = bytes / 1024;
  let unit = units[0];
  for (let index = 1; size >= 1024 && index < units.length; index += 1) {
    size /= 1024;
    unit = units[index];
  }
  return `${size >= 10 ? size.toFixed(1) : size.toFixed(2)} ${unit}`;
}

export function canPreviewHubFile(file) {
  const size = Number(file?.after?.size);
  return file?.is_text === true && file.after != null && Number.isFinite(size) && size >= 0 && size <= HUB_PREVIEW_LIMIT;
}

export function hubFileUnavailableText(reason) {
  return {
    binary_file: '二进制文件不能按文本预览，请下载完整文件查看。',
    invalid_utf8: '文件不是有效的 UTF-8 文本，无法生成正文差异；可下载完整文件查看。',
    text_too_large: '文本超过差异预览限制，未加载正文；可下载完整文件查看。',
    text_too_complex: '文本行数或单行长度超过差异预览限制；可下载完整文件查看。',
  }[reason] || '该侧正文不可用于差异预览，可下载当前完整文件查看。';
}

export function hubMetadataError(error, fallback = '请稍后重试') {
  if (error?.status === 403) return '当前账号没有访问该知识包或版本的权限，授权可能已收回。';
  if (error?.status === 404) return '知识包、版本或文件不存在，也可能已无权访问；请返回列表刷新后重试。';
  if (error?.status === 410) return '该知识包或版本已删除或过期，请返回列表选择其他版本。';
  return error?.message || fallback;
}

export function buildHubImportBody(packageItem, release, name) {
  const projectName = name?.trim() || '';
  if (!packageItem?.ontology_id || !release?.release_id || !release?.package_digest || !projectName) return null;
  return {
    name: projectName,
    ontology_id: packageItem.ontology_id,
    release_id: release.release_id,
    package_digest: release.package_digest,
  };
}

function shellQuote(value) {
  return `'${String(value).replaceAll("'", `'"'"'`)}'`;
}

export function hubPackageCurlPaths(packageId, releaseId = '') {
  const encodedPackage = packageId ? encodeURIComponent(packageId) : '';
  return {
    account: '/api/hub/packages',
    versions: encodedPackage ? `/api/hub/packages/${encodedPackage}/releases` : '',
    release: encodedPackage && releaseId
      ? `/api/hub/package-metadata/${encodedPackage}/changes/${encodeURIComponent(releaseId)}`
      : '',
  };
}

export function normalizeHubOrigin(value) {
  const text = String(value || '').trim();
  let parsed;
  try {
    parsed = new URL(text);
  } catch {
    throw new Error('目标地址需要包含 http:// 或 https://、IP/域名和必要端口');
  }
  if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname) {
    throw new Error('目标地址只支持 HTTP 或 HTTPS');
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash
      || (parsed.pathname && parsed.pathname !== '/')) {
    throw new Error('目标地址只填写协议、IP/域名和端口，不要包含路径或账号信息');
  }
  if (['0.0.0.0', '::', '[::]'].includes(parsed.hostname)) {
    throw new Error('0.0.0.0 或未指定地址只能用于服务监听，不能作为访问目标');
  }
  return parsed.origin;
}

export function buildHubCurlCommand({ origin, path, queryToken, placeholder }) {
  if (queryToken !== undefined && (typeof queryToken !== 'string' || /[\r\n]/.test(queryToken)
      || !/^hubq_[0-9a-f]{32}\.[A-Za-z0-9_-]{43}$/.test(queryToken))) {
    throw new Error('查询凭证不可用，请重新生成');
  }
  const normalizedOrigin = normalizeHubOrigin(origin);
  const url = new URL(path, normalizedOrigin).toString();
  const bearer = queryToken ?? placeholder ?? '请先生成查询凭证';
  return [
    'curl --fail --silent --show-error --request GET \\',
    `  --url ${shellQuote(url)} \\`,
    `  --header ${shellQuote(`Authorization: Bearer ${bearer}`)} \\`,
    `  --header ${shellQuote('Accept: application/json')}`,
  ].join('\n');
}

export function maskHubCurlCommand(command) {
  return String(command || '').split('\n').map((line) => (
    line.replace(/(Authorization: Bearer ).*('(?:\s*\\)?$)/, '$1********$2')
  )).join('\n');
}
