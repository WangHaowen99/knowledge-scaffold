# knowledge-provider/v1

知识后端（provider）对 kb-gateway 提供的接口。kb-gateway 在它之上实现知识库页的管理接口、DA 工具接口（`/v1/tools/*`）和 MCP，消费方只连 gateway。

参考实现是 `service/kb-service`：本契约的路径和数据形状就是 kb-service 现有的 `/v1` 管理接口，kb-service 只额外提供 `GET /v1/capabilities`。其他后端（WeKnora、DA 知识管线）通过适配服务实现同样的路径。

## 1. 角色

| 角色 | 说明 | v1 状态 |
|---|---|---|
| 基础后端（`role: base`） | 拥有知识库数据，负责入库、索引和检索。每个知识库只属于一个基础后端 | 已实现 |
| 增强服务（`role: enhancement`） | 不拥有原始数据，接管少量接口或挂在检索前后、入库事件上 | 仅预留字段，gateway 拒绝注册，见第 8 节 |

## 2. 通用约定

- **传输**：HTTP/1.1，JSON（UTF-8）。上传用 `multipart/form-data`，正文读取返回 `text/markdown` 或 `application/json`。
- **鉴权**：gateway 用 `Authorization: Bearer <后端凭据>` 调用后端，凭据由 gateway 部署配置按环境变量名引用。后端不接受浏览器直连。
- **租户**：gateway 带 `X-Tenant-Id`。v1 只有一个租户，后端可以忽略。
- **ID**：知识库、文档、分块、Wiki 页面的 ID 对 gateway 是不透明字符串，但必须满足两条：
  1. 以该后端注册时配置的 `id_prefix` 开头（最多一个后端的前缀为空，通常是 kb-service；它和「默认后端」无关，默认后端只决定新建知识库建在哪里）。适配服务负责在出参加前缀、入参去前缀。gateway 按最长前缀把请求路由到后端。
  2. 不含 `:`、`,`、`/` 和空白。`:` 留给 DA 的 pageId 和锚点（`{docId}:L1`、`{docId}:{type}:{index}`），`,` 留给 `X-Kb-Scope`。
- **错误**：非 2xx 时返回 `{"error": {"code": "<机器可读>", "message": "<给人看的中文说明>"}}`。404 用 `not_found`，能力不支持用 501 `unsupported`。错误对象可以另带少量标量字段（如重复上传的 `existingDocId`），gateway 原样透传给调用方（最多 10 个，只透传字符串、数字、布尔和 null）。各接口用到的错误码见第 2.1 节。
- **分页**：列表接口用 `limit` / `offset`，响应带 `total`。每个接口的最坏结果大小见第 5 节的上限列。
- **时间**：ISO 8601，带时区。

### 2.1 错误码

| 错误码 | HTTP | 出现在 | 含义 |
|---|---|---|---|
| `not_found` | 404 | 所有按 ID 访问的接口 | 对象不存在 |
| `unsupported` | 501 | 可选能力 | 后端没有声明该能力 |
| `duplicate` | 409 | 入库 | 同一知识库里已有内容相同的文档；错误对象另带 `existingDocId`、`existingStatus`（已有文档的 ID 和解析状态，查不到时为 null） |
| `duplicate_name` | 409 | `POST /v1/kbs`、`PATCH /v1/kbs/{kb_id}` | 已有同名知识库 |
| `bad_encoding` | 400 | 入库文本类文件 | 认不出文字编码，或是二进制文件。适配服务转码时发现，在入库时就拒绝；kb-service 在异步解析时才发现，文档以 `failed` 结束（见下） |
| `url_not_allowed` | 400 | `POST .../documents/url` | 网址指向回环、内网、链路本地等内部或私有地址（含特殊用途 IPv6 前缀里嵌的这类地址），或带用户名口令、非 http(s) 协议。提示里不回显解析出的地址 |
| `url_unresolvable` | 400 | `POST .../documents/url` | 域名解析失败。无法确认它不指向内部地址，所以一律拒绝 |
| `bad_pattern` | 400 | `POST /v1/grep` | 正则写法会导致灾难性回溯（嵌套量词、可重叠的分支） |
| `pattern_timeout` | 400 | `POST /v1/grep` | 正则在时限内没有匹配完 |
| `search_unavailable` | 503 | `POST /v1/search` | 检索整体不可用（如向量模型和全文检索都失败）。部分降级时不报错，见第 5.4 节的 `warnings` |
| `questions_disabled` | 409 | `POST /v1/documents/{doc_id}/questions/regenerate` | 这篇文档适用的设置（知识库配置加上传时的处理设置）没有开启生成问题；kb-service 关闭 RAG 索引时也算 |
| `checksum_mismatch` | 400 | 分块上传 | 大小或 sha256 不符 |
| `upload_cancelled` | 409 | Gateway 分块上传 | 旧会话或批次已因目录删除而失效，需要重新选择文件上传 |
| `ingest_in_progress` | 409 | Gateway 上传、删除 | 等待同一知识库已提交的入库请求超过 30 秒，稍后重试 |

文档解析失败不是 HTTP 错误：文档的 `parse_status` 为 `failed`，`error_message` 写给人看的原因；kb-service 另在 `error_code` 里给出机器可读的原因，如 `mineru_error`（调用 MinerU 识别图片或扫描件失败）、`asr_error`（调用语音转写失败）、`bad_encoding`、`parse_failed`。

## 3. `GET /v1/capabilities`

返回后端声明，格式见 `capabilities.schema.json`。gateway 启动时读取，之后每 60 秒刷新一次。例：

```json
{
  "contract": "knowledge-provider/v1",
  "role": "base",
  "provider": {"type": "weknora", "version": "0.1.0", "label": "WeKnora"},
  "features": ["kbs.write", "ingest.file", "ingest.text", "ingest.url", "documents.delete",
               "documents.reprocess", "documents.cancel", "wiki.read"],
  "file_types": ["pdf", "docx", "md", "txt", "xlsx"],
  "limits": {"max_upload_mb": 100, "max_top_k": 50},
  "config_schema": {"type": "object", "properties": {}}
}
```

## 4. 能力（features）

核心能力不写进 `features`，每个后端都必须实现。

| 能力 | 接口 | 必选 |
|---|---|---|
| （核心）知识库只读 | `GET /v1/kbs`、`GET /v1/kbs/{kb_id}` | 是 |
| （核心）文档只读 | `GET /v1/kbs/{kb_id}/documents`、`GET /v1/documents/{doc_id}` | 是 |
| （核心）正文 | `GET /v1/documents/{doc_id}/content?level=L0\|L1` | 是 |
| （核心）分块 | `GET /v1/documents/{doc_id}/chunks` | 是 |
| （核心）检索 | `POST /v1/search` | 是 |
| `kbs.write` | `POST /v1/kbs`、`PATCH /v1/kbs/{kb_id}`、`DELETE /v1/kbs/{kb_id}` | |
| `kbs.reprocess` | `POST /v1/kbs/{kb_id}/reprocess` | |
| `ingest.file` | `POST /v1/kbs/{kb_id}/documents`（multipart） | |
| `ingest.text` | `POST /v1/kbs/{kb_id}/documents/text` | |
| `ingest.url` | `POST /v1/kbs/{kb_id}/documents/url` | |
| `documents.delete` | `DELETE /v1/documents/{doc_id}` | |
| `documents.reprocess` | `POST /v1/documents/{doc_id}/reprocess` | |
| `documents.cancel` | `POST /v1/documents/{doc_id}/cancel` | |
| `documents.file` | `GET /v1/documents/{doc_id}/file` | |
| `content.L2` | `GET /v1/documents/{doc_id}/content?level=L2`（JSON） | |
| `content.structure` | `GET /v1/documents/{doc_id}/structure`：L1 的分段读取、锚点和目录（DA 的 `expand` 依赖它） | |
| `grep` | `POST /v1/grep`：在 L1 正文里逐行查找（DA 的 `doc_grep`、MCP 的 `grep_documents` 依赖它） | |
| `uploads` | `POST /v1/uploads`、`PUT /v1/uploads/{upload_id}/parts/{index}`、`POST /v1/uploads/{upload_id}/complete`：分块上传 | |
| `wiki.read` | `GET /v1/kbs/{kb_id}/wiki/{status,pages,page,graph}` | |
| `wiki.write` | `PUT/DELETE /v1/kbs/{kb_id}/wiki/page`、`POST .../wiki/{rebuild,finalize}` | |
| `questions` | `POST /v1/documents/{doc_id}/questions/regenerate`、`PUT /v1/chunks/{chunk_id}/questions` | |
| `profile` | `POST /v1/kbs/{kb_id}/profile/{generate,apply}` | |
| `config.meta` | `GET /v1/config/meta`（kb-service 专用的设置元数据） | |
| `tools.da` | 后端自己实现 `POST /v1/tools/{kb_search,expand,doc_grep,wiki_browse,reprocess_document}` | |

v1.1 新增的可选能力（动作、任务、派生视图、后端设置、检索参数、证据定位、原件分段读取、导出、文件夹）见第 9 节。

gateway 只做转发、格式转换和多后端结果合并，不读取正文，也不自己实现知识能力：

- 请求只转给声明了对应能力的后端，否则直接返回 501；一次查询涉及多个后端时，没有该能力的后端被跳过并在结果里注明。
- DA 工具：范围全部落在一个声明了 `tools.da` 的后端上时原样转发；否则 gateway 把 DA 工具调用换算成对应的统一接口（`search`、`content.structure`、`grep` 等），只转换数据格式。
- 不同后端可以共用的实现（L1 窗口、锚点、目录、逐行查找）在 kb-service 的 `kb_service.text_structure` 里，只依赖标准库，适配服务按无依赖方式安装 kb-service 后直接引用；分块上传的会话管理在 `provider-kit` 里。

## 5. 接口与数据形状

字段名用 snake_case。下列字段是 gateway 依赖的部分，后端可以多返回字段（gateway 原样透传给知识库页）。

### 5.1 知识库

`GET /v1/kbs` → `{"items": [Kb]}`，上限：全部知识库，不分页。

`Kb`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | |
| `name` | string | |
| `description` | string | |
| `created_at` / `updated_at` | string | |
| `stats` | object | 至少 `documents`、`completed`、`processing`、`failed`（int）；可另带 `cancelled`，已取消的文档不算作 `completed`；可另带 `queued`，是 `processing` 中还在排队、没开始处理的文档数 |
| `config` | object | 后端私有配置，形状由 `config_schema` 描述 |

`POST /v1/kbs`：`{"name", "description", "config"?}` → 201 `Kb`。`PATCH` 同形状、字段可选。`DELETE` → 204。

### 5.2 文档

`GET /v1/kbs/{kb_id}/documents?status=&q=&limit=100&offset=0` → `{"items": [Document], "total": int}`，`limit` 上限 500。

`Document`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id`、`kb_id` | string | |
| `title`、`file_name`、`file_type` | string | `file_type` 为小写扩展名 |
| `file_size` | int \| null | |
| `folder_path` | string | |
| `source_type` | string | `file` / `text` / `url` |
| `parse_status` | string | `pending` / `processing` / `completed` / `failed` / `cancelled` |
| `error_message` | string \| null | |
| `summary` | string \| null | L0 |
| `summary_error` | string \| null | 可选，摘要生成失败时脱敏后的上游错误，保留 HTTP 状态码和错误原因 |
| `chunk_count` | int \| null | 分块数。适配服务在后端不直接给出时自己统计填写，知识库页据此显示；要读全文才能算出时为 null，见下 |
| `l1_chars` | int \| null | L1 正文长度，未知时为 null |

`GET /v1/documents/{doc_id}?counts=true`：要读全文或全部分块才能算出 `chunk_count`、`l1_chars` 的后端，只在带这个参数时计算并填写（文档已解析完成时）；列表和不带参数的读取不计算，免得拖慢检索工具对文档的查询。已经直接有这两个数的后端忽略这个参数。
| `created_at`、`processed_at` | string \| null | |

入库：

- `POST /v1/kbs/{kb_id}/documents`：multipart，字段 `file`（必选）、`folder_path`、`process_overrides`（JSON 字符串）→ 201 `Document`。
- `POST .../documents/text`：`{"title", "text", "folder_path"?, "process_overrides"?}` → 201 `Document`。
- `POST .../documents/url`：`{"url", "folder_path"?, "process_overrides"?}` → 201 `Document`。

入库是异步的，返回时 `parse_status` 一般为 `pending` 或 `processing`。

### 5.3 正文与分块

- `GET /v1/documents/{doc_id}/content?level=L0` → `text/markdown`，文档摘要，可以为空串。
- `level=L1` → `text/markdown`，完整的结构化 Markdown 正文。上限由后端决定，gateway 自己分页给 DA。
- `level=L2` → `application/json`，解析定位数据（可选能力 `content.L2`）。
- `GET /v1/documents/{doc_id}/chunks?offset=0&limit=20` → `{"items": [Chunk], "total": int, "offset": int}`，`limit` 上限 200，按阅读顺序。

`Chunk`：`id`、`seq`（从 0 起的阅读顺序）、`chunk_type`（`text` / `table` / `image` / …）、`content`、`context_header`（标题路径，可为空串）、`line_start`（在 L1 中的起始行，未知为 null）、`anchor_id`（可为 null）、`source_locators`（`[{page?, bbox?, sheet?, row_start?, row_end?, slide?}]`，`bbox` 的单位见 9.6）。声明 `wiki.read` 的后端可另带 `wiki_pages`：引用这个分块的 Wiki 页面，`[{slug, title, page_type}]`；不知道时不出现。

### 5.4 检索

`POST /v1/search`：

```json
{"query": "…", "kb_ids": ["…"], "top_k": 8, "min_score": null, "rerank": null, "include_wiki": true, "options": null, "trace": false}
```

- `kb_ids` 为空时检索该后端全部知识库。`top_k` 上限 50。
- `min_score` 按 `relevance` 过滤，不按 `score`；`relevance` 始终为 null 的后端忽略它。
- 响应 `{"query": "…", "items": [Hit], "warnings"?: ["…"], "trace"?: {…}}`，按相关度降序。`warnings` 只在部分降级时出现（如向量检索失败、只用了全文检索），每条是给人看的说明；检索整体不可用时返回 503 `search_unavailable`。
- `trace` 为 true 时响应可带 `trace`：`{"counts": {…}, "reranked": bool, "variants"?: ["…"], "elapsed_ms"?: number}`，说明这次检索各步留下多少条。
  - `counts` 的键取下列中后端知道的那些，不知道的不出现：各路召回 `vector`、`keyword`、`question_vector`、`question_keyword`、`wiki_vector`、`wiki_keyword`，之后依次是 `fused`（融合后）、`after_rerank`（重排过阈值）、`selected`（去重、筛选后入选）、`returned`（返回）。后端可另带自己的键（如 DA 知识管线按层级的召回数 `L0`、`L1`、`L2` 和 Wiki 页数 `wiki`），页面不认识的键可以不显示。
  - `reranked`：这次检索有没有经过重排模型。`variants`：扩展出的查询。`elapsed_ms`：后端内的耗时。
  - 跨后端检索时 gateway 不合并 `trace`：只有一个后端给出时才透传，另加 `backend`。

`Hit`：`chunk_id`、`doc_id`、`kb_id`、`seq`、`chunk_type`、`title`（文档标题）、`file_name`、`context_header`、`content`、`score`（后端自己的分数，不同后端之间不可比）、`relevance`（0–1，可为 null）、`line_start`、`anchor_id`、`locators`，可选 `matched_by`（命中途径列表，如 `vector`、`keyword`、`exact`；`exact` 表示查询里的编号、型号等在正文里原样出现，这类命中排在前面）。可选 `folder_path`：文档所在的文件夹（同 `Document.folder_path`，不带首尾 `/`，根目录为空串），Wiki 命中没有这个字段。可选 `tags`：`[str]`，后端想在命中上显示的短标签（如命中所在的层级：摘要 / 概览与结构 / 全文），按顺序显示。Wiki 命中的 `chunk_type` 为 `wiki_page`，另带 `wiki_slug`、`wiki_type`、`wiki_sources`。

跨后端检索由 gateway 并行调用各后端，再按排名融合（RRF，k=60）；gateway 不比较各后端的 `score`。

### 5.5 结构化读取、逐行查找、分块上传

`GET /v1/documents/{doc_id}/structure?offset=0&limit=30000&heading=`（`content.structure`）

- 不带 `heading`：从 `offset` 起最多 `limit` 个字符，结尾尽量落在换行处；`limit=0` 只返回目录和长度。
- 带 `heading`：返回该标题下的整节；找不到时 404。
- 响应：`{"content", "offset", "total_chars", "has_more", "next_offset"?, "outline": ["标题", "  子标题"], "anchors": [{"id": "{docId}:{type}:{index}", "type", "line_start", "preview", "section_title"}]}`。`limit` 上限 200000。

`POST /v1/grep`（`grep`）：`{"pattern", "kb_ids"?, "max_results": 50, "max_lines_per_doc": 10}`。`pattern` 不是合法正则时按字面量查找，长度上限 500；`kb_ids` 为空表示该后端全部知识库。响应：`{"pattern", "search_mode": "regex|literal", "total_matches", "total_documents", "has_more", "matches": [{"doc_id", "kb_id", "title", "file_name", "lines": [{"line_number", "text"}]}]}`。

分块上传（`uploads`）：

- `POST /v1/uploads`：`{"kb_id", "file_name", "file_size", "sha256"?, "folder_path"?, "process_overrides"?}` → 201 `{"upload_id", "part_size", "part_count"}`。`upload_id` 同样带后端的 ID 前缀。
- `PUT /v1/uploads/{upload_id}/parts/{index}`：请求体是该分块的原始字节。
- `POST /v1/uploads/{upload_id}/complete` → 201 `Document`；大小或 sha256 不符时 400 `checksum_mismatch`。

kb-gateway 的分块上传入口另接受可选 `upload_batch_id`（不转发给知识后端，同一次文件/文件夹选择共用一个批次 ID）。删除文件夹或知识库时，Gateway 使对应目录及子目录的旧会话失效，并禁止旧批次继续向被删目录创建会话；后续分块、完成或旧批次初始化请求返回 409 `upload_cancelled`。删除等待已经进入入库的请求完成后再调用后端删除，新批次可在删除结束后重新上传。

该屏障属于当前单进程 Gateway 的内存状态；重启后旧上传会话失效，客户端需重新选择文件。多个 Gateway 实例需要共享会话状态和删除屏障，不能直接依赖实例内状态。取消会话不再提交剩余分块或完成请求，后端暂存分块按其原有过期机制清理。

已经提交后端的入库请求需要确认结果后才能放行删除；同一知识库内等待屏障超过 30 秒时，后续上传或删除返回 409 `ingest_in_progress`，客户端可稍后重试，其他知识库不受影响。后端仍未确认时不会绕过屏障执行删除。

### 5.6 Wiki（`wiki.read` / `wiki.write`）

路径和形状同 kb-service 的 `api/wiki_api.py`：

- `GET /v1/kbs/{kb_id}/wiki/status` → `{"enabled", "pages": {type: n}, "documents": {...}, "pending_jobs", "errors"}`；后端只数到一部分页面时（例如上游只返回有上限的页面图）可以带 `"partial": true`，此时 `pages` 是下限
- `GET .../wiki/pages?type=&q=&limit=200&offset=0` → `{"items": [{id, slug, title, page_type, summary, ...}], "total"}`，`page_type` 取 `summary` / `entity` / `concept` / `index`
- `GET .../wiki/page?slug=` → 页面详情，含 `content`、`links_to`、`linked_from`、`sources`、`source_doc_ids`。`content` 是 Markdown，指向其他页面的链接写作 `[[slug|文字]]`。`sources` 每项 `{id, title, file_name}`，可另带 `folder_path`（同 `Document.folder_path` 的规范化；后端查不到这篇文档时为 null）
- `GET .../wiki/graph?center=&limit=300` → `{"nodes": [{slug, title, page_type, degree}], "edges": [{source, target}]}`。不带 `center` 时取链接数（`degree`，入链加出链）最多的 `limit` 个页面，不含 index 页；带 `center` 时先放该页、再放它的邻居，余下名额同样按链接数补满（链接数相同按 `slug` 排），边只连返回的页面。
- 知识库没开 Wiki 时，`status` 返回 `"enabled": false`，`pages` 和 `graph` 返回空结果（不是错误），`page` 返回 404。
- `slug` 可以含 `/`（如 `entity/pump`），由后端自己校验；gateway 不转发含 `..`、`?`、`#`、`%` 的 slug。

## 6. 健康检查

`GET /healthz` → 200 `{"status": "ok"}`，供容器编排做存活检查。gateway 定时（默认 60 秒）拉取 `GET /v1/capabilities` 判断后端是否可用：连不上、返回不是 JSON 或不符合本接口集的，标为不可用，它的知识库不出现在列表里，其他后端不受影响。

## 7. 合规检查

`contracts/knowledge-provider/v1/tck`（后续补充）对一个后端跑只读用例和可选写用例；新后端接入前要跑通核心部分。

## 8. 增强服务（预留）

v1 只固定字段，不实现路由。`capabilities` 里 `role: enhancement` 的服务会被 gateway 拒绝注册，并在日志里说明原因。预留字段：

| 字段 | 说明 |
|---|---|
| `provides` | 接管的能力，如 `["wiki.read", "wiki.write", "profile"]`。同一知识库上同一能力只能有一家接管 |
| `hooks` | 挂载点：`search.pre`（改写查询）、`search.post`（加工命中）、`document.completed`、`document.deleted`、`kb.deleted` |
| `requires` | 需要基础后端提供的能力，如 `["chunks", "content.L1", "chunks.questions.write"]`；基础后端不满足时拒绝挂载 |
| `capability_groups` | 必须一起接管或一起保留的能力组，如 DA 知识管线的 `["wiki.read", "timeline", "graph"]` |
| `ui` | 自定义界面挂载点，如 `[{"slot": "kb.tab", "title": "…", "entry": "/ui/index.html"}]`，由知识库页用沙箱 iframe 加载 |

预留的基础后端写入能力：`chunks.questions.write`、`documents.summary.write`，供增强服务写回会影响检索的数据。

## 9. v1.1 新增的可选能力

v1.1 只新增可选能力和 capabilities 字段，`contract` 仍是 `knowledge-provider/v1`，不声明这些能力的后端行为不变。设计原则：**按机制扩展，不按某个后端的接口逐个扩展**——后端在 capabilities 里声明自己有哪些动作、视图、设置项和检索参数，gateway 照声明转发、知识库页照声明渲染，新增一个后端的同类功能不用改 gateway 和页面。

| 能力 | 接口 | capabilities 字段 |
|---|---|---|
| `actions` | `POST /v1/kbs/{kb_id}/actions/{action}`、`POST /v1/documents/{doc_id}/actions/{action}` | `actions` |
| `jobs` | `GET /v1/jobs/{job_id}`、`POST /v1/jobs/{job_id}/cancel`、`GET /v1/kbs/{kb_id}/jobs` | |
| `views` | `GET /v1/kbs/{kb_id}/views/{view}`、`GET /v1/documents/{doc_id}/views/{view}` | `views` |
| `settings` | `GET /v1/settings`、`PUT /v1/settings` | `settings_schema` |
| `search.options` | `POST /v1/search` 的 `options` | `search_options_schema` |
| `evidence` | `GET /v1/evidence/{anchor_id}` | |
| `documents.file.range` | `GET /v1/documents/{doc_id}/file` 支持 `Range` | |
| `documents.export` | `GET /v1/documents/{doc_id}/export/{format}` | `export_formats` |
| `folders` | `GET /v1/kbs/{kb_id}/folders` | |
| `folders.delete` | `DELETE /v1/kbs/{kb_id}/folders?path=` | |
| `mineru.settings` | `GET /v1/mineru`、`PUT /v1/mineru`、`POST /v1/mineru/test` | |
| `media.settings` | `GET /v1/media/{kind}`、`PUT /v1/media/{kind}`、`POST /v1/media/{kind}/test`（`kind`：`asr` / `video`） | |

### 9.1 动作（`actions`）

后端自己的操作（整库重新处理、重新生成摘要、重建索引、深度预处理……）统一成「动作」，在 capabilities 里声明：

```json
"actions": [
  {"id": "rebuild_embeddings", "scope": "kb", "label": "重建向量", "confirm": true, "job": true},
  {"id": "regenerate_summary", "scope": "document", "label": "重新生成摘要", "job": false,
   "params_schema": {"type": "object", "properties": {}}}
]
```

| 字段 | 说明 |
|---|---|
| `id` | `^[a-z][a-z0-9_]*$` |
| `scope` | `kb` 或 `document` |
| `label`、`description` | 给人看的文字 |
| `params_schema` | 参数的 JSON Schema，关键字范围同 `config_schema`；没有参数时省略 |
| `confirm` | 为 true 时页面执行前要用户确认（会清掉数据、耗时长或花模型费用的动作） |
| `job` | 为 true 时动作异步执行，响应带任务 |

`POST /v1/{kbs|documents}/{id}/actions/{action}`：请求体 `{"params": {...}}`。响应 200：`{"job": Job}`（`job` 为 true）或 `{"result": 任意 JSON}`。未声明的动作、`scope` 不符的动作返回 501 `unsupported`。gateway 只转发声明过的动作，调用方要有 `manage` 权限；动作不开放给只读密钥（MCP、DA 工具），Agent 不能触发整库重建这类操作。

### 9.2 任务（`jobs`）

`Job`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 带后端前缀 |
| `kb_id`、`doc_id` | string \| null | |
| `action` | string | 产生它的动作 |
| `status` | string | `queued` / `running` / `completed` / `failed` / `cancelled` |
| `progress` | number \| null | 0–1，未知时为 null |
| `message` | string \| null | 当前步骤或失败原因 |
| `cancellable` | bool | |
| `has_report` | bool | 有没有可读的报告 |
| `started_at`、`finished_at` | string \| null | |

- `GET /v1/jobs/{job_id}` → `Job`；`?report=true` 时另带 `report`（`{"media_type": "text/markdown" | "application/json", "content": ...}`）。
- `POST /v1/jobs/{job_id}/cancel` → `Job`；不可取消时 409 `not_cancellable`。
- `GET /v1/kbs/{kb_id}/jobs?status=` → `{"items": [Job]}`，最多返回最近 50 个。

后端可以不保存任务表：任务 ID 只要能让后端自己找回状态即可（比如把知识库和动作编进 ID，状态从后端现有的进度接口推算）。

### 9.3 派生视图（`views`）

后端在 L0/L1/L2 之外的只读内容（LLM 概览、结构图、质量报告、时间线、媒体元数据……）：

```json
"views": [
  {"id": "overview", "scope": "document", "label": "概览", "media_type": "text/markdown"},
  {"id": "timeline", "scope": "kb", "label": "时间线", "media_type": "application/json"}
]
```

`GET /v1/{kbs|documents}/{id}/views/{view}` 返回声明的 `media_type`。这篇文档或这个知识库还没有该视图时返回 404 `not_found`（不是错误，页面显示为空）。`application/json` 视图的形状由后端决定，页面只做通用展示（表格或键值）；需要专门展示的，在 `label` 之外加 `renderer` 提示：

- `timeline` / `table` / `kv`：时间线、表格、键值。
- `text`：`{"text": "…", "label"?: "…"}`，`text` 按原样（保留换行和缩进、不当 Markdown）显示；给了 `label` 时，这篇文档的页签换成这个名字（例如退回到另一种来源时说明来源）。
- `image_info`：`{"description"?, "ocr_text"?, "ocr_status"?, "width"?, "height"?, "exif"?}`，图片的视觉描述、识别出的文字和尺寸。

文档视图在文档详情里排在「摘要」和「正文」两个页签之间；声明了 `"after": "content"` 的排在「正文」之后。声明了 `slot` 的文档视图不单独占页签：

- `"slot": "content"`：正文的另一种格式。页面在正文页签上显示格式切换，正文本身那一格叫 `base_label`（缺省「正文」），另一格叫 `label`；这篇文档取不到该视图（404）时不显示切换。
- `"slot": "file"`：原件的补充信息，显示在原件预览下方；取不到时不显示。

后端对摘要、正文、原件三个页签有自己的叫法时，在 capabilities 里声明 `tab_labels`，页面换上这个名字，内容不变：

```json
"tab_labels": {"summary": "摘要 L0", "content": "结构 L1", "file": "预览"}
```

只认 `summary`（L0 摘要）、`content`（L1 正文，检索结果的行号指向它）和 `file`（原件预览）。后端的文档没有页面意义上的分块、或者不想显示解析信息时，声明 `"hide_tabs": ["chunks", "info"]`，页面就不显示「分块」「解析信息」两个页签（原件预览上也不画分块框）；只认这两个值。DA 知识管线用它按 DA 的叫法显示三层：契约的 L1 正文是 DA 的结构化正文（没有结构页时是全文），即「结构 L1」的 Markdown；DocTags 是 `"slot": "content"` 的视图 `doctags`（「DT」）；「原始 L2」是视图 `raw`，优先解析器的原始 JSON，没有时退回全文并把页签改成「原始 L2 (Fulltext)」；图片的描述和 OCR 文字是 `"slot": "file"` 的视图 `media_info`。

### 9.4 后端设置（`settings`）

后端级（不是知识库级）的设置，比如模型、解析器地址、解析策略。`settings_schema` 用 `config_schema` 的关键字，另加 `"x-secret": true` 标记只写字段。

- `GET /v1/settings` → 当前值；`x-secret` 字段已设置时返回 `"******"`，未设置时返回 null 或空字符串。
- `PUT /v1/settings`：只带要改的字段；`x-secret` 字段传 `"******"` 表示不变。响应同 GET。需要 `manage` 权限。
- 可选 `POST /v1/settings/test`：管理员对候选设置执行最小连通性测试。WeKnora 请求为 `{"kind": "chat" | "embedding", "model_id"?, "name", "base_url", "provider"?, "api_key", "dimension"?}`；`dimension` 对 embedding 必填。返回 `{"ok", "kind", "elapsed_ms", "error", "dimension", "observations"}`，错误经过网络地址及凭据脱敏，保留上游状态码和原因。测试不会覆盖现有模型，临时副本在测试后删除。
- WeKnora 的 `PUT /v1/settings` 接受 `chat` 和/或 `embedding` 完整对象，对所有待修改项强制测试；任一失败时不更新现有模型，返回 400 `model_test_failed`，错误对象附带标量 `kind` 和 `upstream_error`（gateway 原样透传）。成功响应附带 `test_results`。掩码保留服务端密钥，空字符串清除密钥。模型参数和密钥使用独立上游接口写入；上游不提供跨模型事务，测试全部通过后的写入若中断可能部分成功，应重新读取设置核对。
- gateway 的设置查询、修改和测试要求管理员权限；插件使用 `settings.get`、`settings.put`、`settings.test`，测试与修改的请求对象放在 `values` 中。
- 改动是否需要重启、会不会触发重建索引，由后端在字段 `description` 里写明。

### 9.5 检索参数（`search.options`）

`search_options_schema` 描述 `POST /v1/search` 里 `options` 能放什么（如检索模式、检索的层级、页面类型）。一次检索跨多个后端时，各后端忽略自己不认识的键。

### 9.6 证据定位（`evidence`）

`GET /v1/evidence/{anchor_id}`，锚点 ID 形如 `{docId}:{type}:{index}`，gateway 按冒号前的文档 ID 路由：

```json
{"anchor_id": "…", "doc_id": "…", "kb_id": "…", "title": "…", "file_name": "…",
 "section_title": "…", "text": "锚点处的原文", "context_before": "…", "context_after": "…",
 "locators": [{"page": 3, "bbox": [72.0, 140.5, 520.0, 188.0]}]}
```

`locators` 沿用 5.3 的形状，另加 `line_start` / `line_end`（在 L1 中的行号）、`time_start` / `time_end`（音视频，单位秒）。`bbox` 是 `[x0, y0, x1, y1]`，原点在页面左上，单位是 PDF 坐标（点）；四个值都在 0–1 之间时表示占页面宽、高的比例（WeKnora 的解析服务给的是比例，kb-service 和 WeKnora 后端原样转出）。

### 9.7 原件分段读取、导出

- `documents.file.range`：`GET /v1/documents/{doc_id}/file` 支持 `Range: bytes=a-b`，返回 206 和 `Content-Range`；gateway 原样转发 `Range`、`Content-Range`、`Accept-Ranges`。页面靠它分段取原件预览，不用一次读完。
- `documents.export`：`GET /v1/documents/{doc_id}/export/{format}`，`format` 取自 `export_formats`（如 `["md", "html", "json"]`），返回附件。

### 9.8 文件夹（`folders` / `folders.delete`）

- `GET /v1/kbs/{kb_id}/folders` → `{"items": [{"path": "a/b", "documents": 12}]}`，`path` 不带首尾 `/`，根目录不列出。只有子文件夹里有文档的文件夹也列出；`documents` 含子目录。
  - 可在响应顶层带 `stats`（含义同 5.1）：从与全部文件夹相同的文档快照计算，包含根目录文件。客户端将这组状态数与所有文件夹一起更新，避免处理进度变化时读取不同时间点的计数。
  - 每项可另带含子目录的统计：`completed`、`processing`、`queued`、`failed`、`cancelled`（含义同 5.1 的 `stats`），`chunks`（分块数），`file_types`（按文件类型的文档数，如 `{"pdf": 3}`）。没有的字段不出现。
- 声明 `folders` 的后端，`GET /v1/kbs/{kb_id}/documents` 还接受 `folder=a/b`：只列该目录（含子目录）下的文档，`total` 也按筛选后计数。
  - 另可接受 `recursive=false`：只列该目录本身的文档，不含子目录；不带 `folder` 时只列根目录的文档。不认识这个参数的后端照常返回含子目录的结果。
- `DELETE /v1/kbs/{kb_id}/folders?path=a/b` → 204，删除该目录下（含子目录）的全部文档。

### 9.9 MinerU 设置（`mineru.settings`）

整套部署共用一份 MinerU 设置：知识库页保存在 gateway 里，gateway 交给每个声明了 `mineru.settings` 的后端。保存时交一次；后端每次变得可用（第一次应答、重启或断开后恢复）时再交一次，免得后端自己的那份被部署步骤重置。还没保存过时 gateway 不交，后端用自己部署时的 MinerU 配置。

设置的形状：`{"enabled": true, "api_url": "http://mineru.example.com:8000", "mode": "pipeline"}`。

- `api_url`：http(s) 地址，不带用户名、密码、查询参数和锚点，末尾不带 `/`。`enabled` 为 true 时必填。
- `mode`：`pipeline` / `hybrid` / `vlm`。后端换成 mineru-api 3.x 的后端名：`pipeline`、`hybrid-auto-engine`、`vlm-auto-engine`。

后端的接口（都要 `manage` 权限）：

- `GET /v1/mineru` → 现在生效的设置，加上 `source`（`settings`：gateway 交来的；`deployment`：部署配置）和 `status`（`{"available", "version", "message"}`，后端从自己的网络访问 MinerU 的 `/health` 得到）。
- `PUT /v1/mineru`：采用 gateway 交来的设置，保存在后端自己那里（重启后仍然有效），从下一次解析起生效。不合规时回 400。响应同 GET。
- `POST /v1/mineru/test`，请求体 `{"api_url": "…"}` → `{"available", "version", "message"}`：只测试，不保存。MinerU 4.x（只有 `/v1` 接口）在 `message` 里说明不支持。

kb-service 将图片和扫描版 PDF 交给 MinerU。WeKnora 适配器直接用 MinerU 识别上传的图片，PDF 和 Office 文件沿用 WeKnora 的 MinerU 引擎规则。DA 知识管线（平台）按自己的解析流程将 PDF、Office 文件和图片交给 MinerU。

gateway 给知识库页的接口（`manage` 权限）：

- `GET /v1/mineru` → `{"saved", "modes", "checks", "backends": [{"id", "label", "healthy", "supported"}]}`：不访问后端和 MinerU，页面打开时用。`checks` 是保存下来的测试结果，按 MinerU 地址：`{地址: {"connectivity": {"tested_at", "backends"}, "modes": {模式: 校验结果}, "updated_at"}}`，最多保留最近 20 个地址。
- `GET /v1/mineru/status` → `{"backends": [{"id", "label", "healthy", "supported", "current" | "error"}]}`：逐个问后端现在生效的设置和能否连上 MinerU。
- `PUT /v1/mineru`：保存并交给各后端，`backends` 里是各后端采用后的结果。
- `POST /v1/mineru/test` → `{"api_url", "tested_at", "backends": [{…, "status" | "error"}]}`，结果存进 `checks`。

测试结果一直保存，直到对同一个地址再测一次：MinerU 的部署后来变了，由用户自己重新测试，gateway 不会自己重测。

`POST /v1/mineru/check`，请求体 `{"api_url", "mode", "fresh"?}`：校验这台 MinerU 能不能按这个模式解析。mineru-api 3.x 的 `/health` 不报告模型和加速卡，gateway 就用这个模式实际解析一页合成 PDF，最多等 90 秒，结果按地址和模式存进 `checks`，之后直接返回保存的结果（`fresh: true` 重新校验）。返回 `{"api_url", "mode", "supported", "slow", "seconds", "message", "checked_at"}`：`supported` 为 false 时 `message` 说明缺什么（例如 hybrid、vlm 需要的视觉大模型权重）；为 null 表示 90 秒内没解析完，这个模式在这台 MinerU 上很慢；`slow` 为 true 表示能用但一页就很久（多半没有 GPU / NPU）。`PUT /v1/mineru` 拒绝保存校验结果为 `supported: false` 的模式（400，`mode_unsupported`），重新校验通过后才能保存。mineru-api 不能取消任务，没等完的试解析会在 MinerU 上自己跑完。

### 9.10 语音转写与视频理解设置（`media.settings`）

音频和视频除了 MinerU 之外还要两个模型服务：`asr`（语音转写，转写音频文件和视频音轨）和 `video`（视频理解，描述视频关键帧的视觉模型）。和 MinerU 一样，整套部署每种各一份设置：知识库页保存在 gateway 里，gateway 交给每个声明了 `media.settings` 的后端，保存时交一次，后端每次变得可用时再交一次；还没保存过时 gateway 不交，后端用自己部署时的配置。

设置的形状：`{"enabled": true, "api_url": "https://models.example.com/v1", "model": "whisper-1", "api_key": "…"}`。

- 两种服务都按 OpenAI 兼容接口调用：语音转写用 `POST {api_url}/audio/transcriptions`（模型名含 `qwen-audio` 时按 Qwen-Audio 的对话接口调用），视频理解用对话接口传图片。地址不以 `/v1` 结尾时调用方补上。
- `api_url` 为空表示沿用这个后端自己的主模型服务（地址和密钥）。地址的校验同 9.9（http/https、不带用户名密码和查询参数、拒绝环回地址）。
- `model`：开启时必填。`api_key` 可选，**只写不读**：所有响应里有密钥时给 `"******"`，没有时给 `""`；请求里给 `"******"` 表示保留已保存的密钥。gateway 把密钥存在自己状态目录里只有属主可读的文件中，交给后端时给真实值。

后端的接口：

- `GET /v1/media/{kind}` → 现在生效的设置（密钥打码），加上 `source`（`settings` / `deployment`）和 `status`（`{"available", "message"}`，开启时后端从自己的网络访问 `{api_url}/models` 得到；回 401、403 判为密钥错误，其余 5xx 以下的应答都算能访问）。
- `PUT /v1/media/{kind}`：采用 gateway 交来的设置，从下一次解析起生效。不合规时回 400。响应同 GET。
- `POST /v1/media/{kind}/test`，请求体 `{"api_url", "api_key", "model"}` → `{"available", "message"}`：按解析时的方式实际调用一次（语音转写发 1 秒静音，视频理解发一张小图），只测试，不保存；`message` 说明用的接口，失败时带上服务给的原因。

gateway 给知识库页的接口（`manage` 权限，修改要管理员）：

- `GET /v1/media/{kind}` → `{"kind", "saved", "backends": [{"id", "label", "healthy", "supported"}]}`：不访问后端。
- `GET /v1/media/{kind}/status` → `{"backends": [{…, "current" | "error"}]}`。
- `PUT /v1/media/{kind}` → `{"kind", "saved", "backends"}`：保存并交给各后端。
- `POST /v1/media/{kind}/test`，请求体 `{"api_url", "api_key", "model"}` → `{"api_url", "tested_at", "backends": [{…, "status" | "error"}]}`。不保存测试结果。

保存或重新下发解析设置后，gateway 重新读取后端支持的文件类型。开启 MinerU 后可以上传图片，开启语音转写后可以上传音频和视频，单独开启视频理解也可以上传视频。

kb-service 将语音转写和视频理解设置存入 `parser_settings`。worker 处理图片、音频或视频时读取对应设置，将识别文字、转写内容或画面描述作为正文入库。语音服务返回时间戳时，分块能定位到原件的对应时间。

WeKnora 适配器复用同一组解析器，把提取的 Markdown 交给 WeKnora 分块和索引。文档 ID 关联适配器数据卷中的原件，列表、搜索结果和原件下载使用原文件名。WeKnora 对这类文档执行重新解析时，会重新索引上次提取的正文。要改用新的解析模型提取正文，需要重新上传原件。

DA 知识管线（平台）的适配服务把设置写进平台数据库：`settings.providers` 里加一个模型服务（`kb-suite-asr` / `kb-suite-video`，带 `"source": "kb-suite"`），把 `audio_transcribe` / `video_understand` 角色指向它；语音转写另把 `module_states` 里 `asr` 一行的 `mode` 设为 `remote`（关闭时为 `disabled`）。语音转写开启时它声明音频和视频文件类型，只开视频理解时只声明视频。
## Gateway 会话知识库选择

此接口由 kb-gateway 提供，不要求三个知识后端实现，也不依赖本体服务。

- `GET /v1/sessions/{session_id}/knowledge-context`：返回 `{agent: null, kbs: [{kb_id, name, folder?}], package: null, connectors: [], locked: false}`；没有保存过时返回 404，已清空时返回 200 和空 `kbs`。
- `PUT /v1/sessions/{session_id}/knowledge-context`：仅接受 `{kbs: [...]}`，最多 50 个引用；校验知识库读取权限，名称取后端当前元数据。读取时重新校验权限，失去权限或已删除的知识库不再返回。
- 启用信任层时必须提供用户委托令牌，`sid` 与路径会话一致；会话选择按首次保存的租户、用户隔离并持久化。普通服务密钥或仅绑定的引擎会话不能替代该委托。保存选择只需 `retrieve` / `kb:read`，不授予知识库内容写权限。
- Jiuwen、DeepAnalyze 使用此接口；建模、消费继续使用 `ontology-agent/v1` 的原有会话上下文接口。
