// 三类对外知识包查询接口（包列表、版本列表、版本详情）的字段文档与 Markdown 源码生成。

export const HUB_QUERY_API_DOCS = {
  account: {
    key: 'account',
    title: '当前账号知识包列表',
    method: 'GET',
    path: '/api/hub/packages',
    summary: '列出当前查询凭证对应账号已获授权的全部知识包（含共享包）及其最新版本号，用于获取包标识 ontology_id。',
    queryParams: [
      { name: 'offset', type: 'integer', defaultValue: '0', meaning: '分页偏移量', usage: '从第几条记录之后开始返回（0 表示从第 1 条开始），必须 ≥ 0。' },
      { name: 'limit', type: 'integer', defaultValue: '20', meaning: '每页返回条数', usage: '范围 1–100；服务端可能因响应体大小返回短页，请以 next_offset 为准继续翻页。' },
    ],
    fields: [
      { field: 'items', type: 'array<object>', meaning: '知识包列表', usage: '当前页可见的知识包摘要数组，按最近发布时间倒序排列。' },
      { field: 'total', type: 'integer', meaning: '知识包总数', usage: '当前账号可见的知识包总数量。' },
      { field: 'offset', type: 'integer', meaning: '当前偏移量', usage: '本次查询生效的分页起始位置。' },
      { field: 'limit', type: 'integer', meaning: '当前页上限', usage: '本次查询生效的单页条数上限。' },
      { field: 'next_offset', type: 'integer | null', meaning: '下一页偏移量', usage: '非 null 时可作为下一次请求的 offset 继续拉取；为 null 表示已到最后一页。' },
      { field: 'items[].ontology_id', type: 'string', meaning: '知识包唯一标识', usage: '作为版本列表、版本详情接口路径中的 {package_id} 使用。' },
      { field: 'items[].name', type: 'string', meaning: '知识包名称', usage: 'manifest.yaml 中的展示名称。' },
      { field: 'items[].latest_release_version', type: 'string', meaning: '最新版本号', usage: '该知识包当前最新正式版本（若尚无正式版则为最新评测快照版本）。' },
      { field: 'items[].version', type: 'string', meaning: '当前代表版本号', usage: '与 latest_release_version 对应，表示列表项所指向的版本号。' },
      { field: 'items[].release_id', type: 'string', meaning: '最新版本 ID', usage: '可直接作为版本详情接口路径中的 {release_id} 使用（仅正式版支持版本详情）。' },
      { field: 'items[].kind', type: 'string', meaning: '版本类型', usage: 'release 表示正式版本，evaluation_snapshot 表示评测快照。' },
      { field: 'items[].source_service', type: 'string', meaning: '发布来源服务', usage: 'modeling（建模服务）、consumer（消费服务）或 evaluation（独立评测）。' },
      { field: 'items[].change_type', type: 'string', meaning: '变更类型', usage: 'modeling_content（建模内容）、external_import（外部导入）或 mapping_update（映射更新）。' },
      { field: 'items[].package_digest', type: 'string', meaning: '知识包 SHA-256 摘要', usage: '64 位十六进制哈希，用于校验包文件完整性或比对两版字节是否一致。' },
      { field: 'items[].size', type: 'integer', meaning: '包大小（字节）', usage: '归档 ZIP 文件的字节大小。' },
      { field: 'items[].filename', type: 'string', meaning: '归档文件名', usage: '下载该版本 ZIP 时的标准文件名。' },
      { field: 'items[].creator', type: 'object | null', meaning: '发布人身份', usage: '包含 issuer（认证签发方）与 sub（发布账号名）。' },
      { field: 'items[].committed_at', type: 'string', meaning: '提交发布时间', usage: 'ISO-8601 UTC 时间戳，表示版本在 Hub 归档完成的时间。' },
      { field: 'items[].status', type: 'string', meaning: '发布请求状态', usage: '列表仅返回已归档记录，固定为 committed。' },
    ],
  },
  versions: {
    key: 'versions',
    title: '指定知识包的版本列表',
    method: 'GET',
    path: '/api/hub/packages/{package_id}/releases',
    summary: '按发布时间倒序返回指定知识包的全部正式版本与发布回执，用于选定目标版本并获取 release_id。',
    queryParams: [
      { name: 'offset', type: 'integer', defaultValue: '0', meaning: '分页偏移量', usage: '从第几条版本记录之后开始返回，必须 ≥ 0。' },
      { name: 'limit', type: 'integer', defaultValue: '20', meaning: '每页返回条数', usage: '范围 1–100；配合返回的 next_offset 翻页。' },
    ],
    fields: [
      { field: 'items', type: 'array<object>', meaning: '正式版本列表', usage: '该知识包的正式版本回执数组，按 committed_at 倒序排列。' },
      { field: 'total', type: 'integer', meaning: '正式版本总数', usage: '该知识包已归档的正式版本总数量。' },
      { field: 'offset', type: 'integer', meaning: '当前偏移量', usage: '本次查询生效的分页起始位置。' },
      { field: 'limit', type: 'integer', meaning: '当前页上限', usage: '本次查询生效的单页条数上限。' },
      { field: 'next_offset', type: 'integer | null', meaning: '下一页偏移量', usage: '非 null 时继续传入 offset 翻页；为 null 表示已到末页。' },
      { field: 'items[].release_id', type: 'string', meaning: '版本唯一标识', usage: '作为版本详情接口路径中的 {release_id} 使用。' },
      { field: 'items[].version', type: 'string', meaning: '版本号', usage: '由 Hub 分配的正式版本号（如 0.1.1、0.1.2）。' },
      { field: 'items[].ontology_id', type: 'string', meaning: '知识包唯一标识', usage: '所属知识包的 package_id。' },
      { field: 'items[].name', type: 'string', meaning: '知识包名称', usage: '该版本 manifest.yaml 中的包名称。' },
      { field: 'items[].filename', type: 'string', meaning: '归档文件名', usage: '该版本 ZIP 归档文件名。' },
      { field: 'items[].kind', type: 'string', meaning: '版本类型', usage: '查询凭证仅允许查询正式版本，固定为 release。' },
      { field: 'items[].source_service', type: 'string', meaning: '发布来源服务', usage: 'modeling（建模服务）、consumer（消费服务）或 evaluation（独立评测）。' },
      { field: 'items[].change_type', type: 'string', meaning: '变更类型', usage: 'modeling_content（建模内容）、external_import（外部导入）或 mapping_update（映射更新）。' },
      { field: 'items[].package_digest', type: 'string', meaning: '知识包 SHA-256 摘要', usage: '该版本 ZIP 的 SHA-256 哈希值，可用于一致性校验。' },
      { field: 'items[].size', type: 'integer', meaning: '包大小（字节）', usage: '该版本 ZIP 文件的字节数。' },
      { field: 'items[].creator', type: 'object | null', meaning: '发布人身份', usage: '包含 issuer（签发方）与 sub（发布账号名）。' },
      { field: 'items[].committed_at', type: 'string', meaning: '提交发布时间', usage: 'ISO-8601 UTC 时间戳，表示正式版归档完成时间。' },
      { field: 'items[].created_at', type: 'string', meaning: '发布请求创建时间', usage: 'ISO-8601 UTC 时间戳，表示预留版本号的时间。' },
      { field: 'items[].base_release_id', type: 'string | null', meaning: '派生基线版本 ID', usage: '若本次发布基于某个已有版本迭代，记录其基线 release_id；首次发布为 null。' },
      { field: 'items[].base_digest', type: 'string | null', meaning: '派生基线包摘要', usage: '基线版本对应的 SHA-256 摘要。' },
      { field: 'items[].status', type: 'string', meaning: '发布状态', usage: '已归档正式版本固定为 committed。' },
    ],
  },
  release: {
    key: 'release',
    title: '指定版本的详细信息',
    method: 'GET',
    path: '/api/hub/package-metadata/{package_id}/changes/{release_id}',
    summary: '查询指定正式版本的发布元数据、上一正式版与派生基线、版本差异摘要（手填 / AI / 规则）以及文件增删改统计。',
    queryParams: [],
    fields: [
      { field: 'ontology_id', type: 'string', meaning: '知识包唯一标识', usage: '所属知识包的 package_id。' },
      { field: 'release_id', type: 'string', meaning: '当前版本 ID', usage: '当前查询的正式版本唯一标识。' },
      { field: 'version', type: 'string', meaning: '当前版本号', usage: '该正式版的版本号（如 0.1.4）。' },
      { field: 'name', type: 'string', meaning: '知识包名称', usage: '该版本 manifest.yaml 中的包名。' },
      { field: 'filename', type: 'string', meaning: '归档文件名', usage: '该版本 ZIP 文件名。' },
      { field: 'kind', type: 'string', meaning: '版本类型', usage: '固定为 release（正式版本）。' },
      { field: 'source_service', type: 'string', meaning: '发布来源服务', usage: 'modeling（建模服务）、consumer（消费服务）或 evaluation（独立评测）。' },
      { field: 'change_type', type: 'string', meaning: '变更类型', usage: 'modeling_content（建模内容）、external_import（外部导入）或 mapping_update（映射更新）。' },
      { field: 'package_digest', type: 'string', meaning: '当前版本包摘要', usage: '当前版本 ZIP 的 SHA-256 哈希。' },
      { field: 'size', type: 'integer', meaning: '包大小（字节）', usage: '当前版本 ZIP 的字节数。' },
      { field: 'published_at', type: 'string', meaning: '发布时间', usage: 'ISO-8601 UTC 时间戳，与 committed_at 一致，供展示和排序。' },
      { field: 'committed_at', type: 'string', meaning: '归档提交时间', usage: 'ISO-8601 UTC 时间戳。' },
      { field: 'publisher', type: 'object | null', meaning: '发布人身份', usage: '包含 issuer（认证签发方）与 sub（发布账号名）。' },
      { field: 'previous_release_id', type: 'string | null', meaning: '上一正式版 ID', usage: '本次差异对比所固定的上一正式版 release_id；首次发布为 null。' },
      { field: 'previous_version', type: 'string | null', meaning: '上一正式版本号', usage: '上一正式版的版本号；首次发布为 null。' },
      { field: 'previous', type: 'object | null', meaning: '上一正式版关联信息', usage: '含 version、release_id、package_digest、published_at、publisher，用于版本链追溯。' },
      { field: 'base_release_id', type: 'string | null', meaning: '派生基线版本 ID', usage: '建模或映射更新所基于的源版本 ID。' },
      { field: 'base_digest', type: 'string | null', meaning: '派生基线包摘要', usage: '基线版本的 SHA-256 摘要。' },
      { field: 'base', type: 'object | null', meaning: '派生基线关联信息', usage: '结构同 previous，记录派生来源版本的身份与发布信息。' },
      { field: 'summary_text', type: 'string', meaning: '版本差异摘要正文', usage: '面向阅读的变更摘要文本；当 summary_status 为 pending 或 failed 时为空字符串。' },
      { field: 'summary_source', type: 'string', meaning: '摘要来源', usage: 'manual（发布时手填）、ai（AI 后台生成）或 rule（按文件差异规则生成）。' },
      { field: 'summary_status', type: 'string', meaning: '摘要生成状态', usage: 'ready（已就绪可直接读取 summary_text）、pending（AI 生成中，可稍后轮询）、failed（生成失败）。' },
      { field: 'summary.files', type: 'object', meaning: '文件变更总计', usage: '含 added（新增）、modified（修改）、deleted（删除）、unchanged（未变化）四个整数字段。' },
      {
        field: 'summary.categories',
        type: 'object',
        meaning: '按文件类别统计',
        usage:
          '键为类别（objects/operations/solver/rules/metrics/scripts/mappings/manifest/index/other），值为对应的增删改未变计数。',
      },
      { field: 'summary.affected_categories', type: 'array<string>', meaning: '受影响类别列表', usage: '本次发生新增、修改或删除的文件类别集合，用于快速判断影响范围。' },
      { field: 'summary_points', type: 'array<object>', meaning: '规则提炼的变更要点', usage: '最多 5 条关键文件变更要点，每条含 path、category、status、aspects（变更章节/字段）与 text。' },
      { field: 'iteration_commits', type: 'array<object>', meaning: '版本间迭代 Git 提交集合', usage: '当前版本较上一正式版之间每次建模迭代的主线 Git 提交记录（倒序，最多 200 条）；首次发布包含截至当前版本的主线提交，历史旧版本或外部导入为空数组。' },
      { field: 'iteration_commits[].commit', type: 'string', meaning: '提交 SHA', usage: '建模工作区该次迭代的 Git 提交哈希。' },
      { field: 'iteration_commits[].version_label', type: 'string | null', meaning: '迭代版本号', usage: '项目内的迭代标签（如 v0.12）。' },
      { field: 'iteration_commits[].message', type: 'string', meaning: '提交主题说明', usage: '该次迭代的 Git commit 主题（subject）。' },
      { field: 'iteration_commits[].author', type: 'string', meaning: '提交作者', usage: '发起该次迭代的用户或系统来源。' },
      { field: 'iteration_commits[].source', type: 'string', meaning: '迭代来源', usage: '如 assistant、web、studio、mcp、autobuild、plugin、revert、import。' },
      { field: 'iteration_commits[].committed_at', type: 'string | null', meaning: '提交时间', usage: 'ISO-8601 UTC 时间戳。' },
    ],
  },
};

function escapeCell(value) {
  return String(value ?? '').replace(/\|/g, '\\|').replace(/\r?\n/g, ' ');
}

export function formatHubQueryApiDocMarkdown(doc) {
  if (!doc) return '';
  const lines = [
    `## ${doc.title}`,
    '',
    `- **请求方式**：\`${doc.method}\``,
    `- **接口路径**：\`${doc.path}\``,
    '- **鉴权方式**：请求头 `Authorization: Bearer <查询凭证>`，无请求体',
    `- **接口说明**：${doc.summary}`,
    '',
  ];
  if (Array.isArray(doc.queryParams) && doc.queryParams.length > 0) {
    lines.push('### 查询参数（Query）', '');
    lines.push('| 参数名 | 类型 | 默认值 | 含义 | 用途说明 |');
    lines.push('| :--- | :--- | :--- | :--- | :--- |');
    for (const param of doc.queryParams) {
      lines.push(
        `| \`${escapeCell(param.name)}\` | \`${escapeCell(param.type)}\` | \`${escapeCell(param.defaultValue)}\` | ${escapeCell(param.meaning)} | ${escapeCell(param.usage)} |`,
      );
    }
    lines.push('');
  }
  lines.push('### 响应字段说明（JSON）', '');
  lines.push('| 字段名 | 类型 | 含义 | 用途说明 |');
  lines.push('| :--- | :--- | :--- | :--- |');
  for (const row of doc.fields || []) {
    lines.push(
      `| \`${escapeCell(row.field)}\` | \`${escapeCell(row.type)}\` | ${escapeCell(row.meaning)} | ${escapeCell(row.usage)} |`,
    );
  }
  return lines.join('\n');
}
