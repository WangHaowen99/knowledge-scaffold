# Hub API

包、授权与资料 API 使用用户 Bearer 身份及 `X-Hub-Service-Token`。下文列出的三条查询也接受 Hub 查询凭证。
Hub 在线校验用户身份，再检查 ontology_id 的授权集合；服务凭据不能替代用户权限。
manifest.yaml 继续使用 id，API 统一称 ontology_id，不接受旧字段。

## 独立 Mapping 删除

`POST /api/packages/{ontology_id}/mappings/families/{family_id}/removal` 由消费服务在评测授权请求中调用。校验用户包权限、发布人和完整的 `mapping_ids`。默认预览；消费端在选用锁内确认没有工作空间引用后才传 `confirm=true`。整组撤回标记原子写入，重复确认可重试；历史版本保留但不可选用，目录排除该组并释放名称。

## 发布

| 方法与路径 | 输入 | 输出 |
| --- | --- | --- |
| POST /api/package-publish-requests | request_id、ontology_id、change_type、kind、input_digest；派生带 base_release_id/base_digest；external_import 带 version；可选 summary_mode（manual/ai/rule）、summary_text（manual 时必填，≤1000 字）与 iteration_commits（本次较上一正式版之间的主线迭代 Git 提交集合，最多 200 条） | 201 新预留 / 200 原请求；release_id、version、状态和过期时间 |
| PUT /api/package-publish-requests/{request_id}/content | multipart file、X-Package-Digest | 校验后的 name、version、filename、摘要和大小 |
| POST /api/package-publish-requests/{request_id}/commit | 无 | committed 回执；重复版本 existing=true |
| GET /api/package-publish-requests/{request_id} | 无 | 原用户和原服务的请求状态 |

modeling 只允许 modeling_content，evaluation 只允许 mapping_update，consumer 只允许正式 external_import。
正式自动版本为 0.1.N，快照为基础版本-eval.N。基础版本无需最新，但 ID 和摘要必须一致。
mapping 仅允许修改 mapping 和清单 version。

同版本同 ZIP 摘要复用原 release_id；同版本不同摘要返回 409 version_conflict。
实际上传字节必须核验，始终先鉴权。新 ID 只有提交成功才获得初始授权，其他新建竞争者不能自动获得授权。
所有请求以用户、服务、request_id 幂等；改变输入报冲突。预留请求不对包列表公开。

## 查询与下载

| API | 输出 |
| --- | --- |
| GET /api/packages | 当前用户授权的包摘要分页 |
| GET /api/packages/{ontology_id} | 单包摘要 |
| GET /api/packages/{ontology_id}/releases | kind 默认 release；可取 evaluation_snapshot |
| GET /api/packages/{ontology_id}/releases/{release_id} | 固定版本回执 |
| GET /api/packages/{ontology_id}/releases/{release_id}/package | 原 ZIP、Content-Length、X-Package-Digest |

回执包含 ontology_id、name、version、release_id、kind、source_service、package_digest、size 和时间；派生另含基础引用。
新版本另含 creator 对象（issuer、sub），由 Hub 从已验证的发布用户身份生成，不接受客户端指定。发布回执、请求状态、版本详情和列表均返回该字段；每个版本保留自己的 creator，同版本同内容重复上传保留原版本的 creator。旧版本没有 creator 时省略该字段，不回填。
调用服务须将 creator.issuer 与 creator.sub 同时与当前用户的可信身份匹配，以区分本人发布和其他授权用户发布；issuer 须使用 Hub 的 HUB_AUTH_ISSUER（未设置时为 HUB_AUTH_URL 去除末尾斜杠），不能只比较 sub。缺少 creator 表示发布者未知；该字段不改变授权规则。
包摘要取最新提交正式版本，无正式版本取最新快照。列表采用 offset/limit（默认20、最大100），返回 items/total/next_offset。
包摘要中的 creator 属于所展示的最新版本，不表示整个包的首版创建者。
展示文件名为去连字符本体前12位-安全化包名-版本.zip；不改变归档字节和摘要。

## Hub 查询凭证

onto-modeling 的「查询接口调用」弹框通过以下 Hub 接口管理当前账号的凭证。只有 onto-modeling 服务可代表已登录账号申请、查看和销毁凭证。每个账号同时最多持有 3 枚有效凭证。超出上限返回 `409 query_credential_exists`，到期或销毁后可重新申请。

| 方法与路径 | 输入和结果 |
| --- | --- |
| `POST /api/package-query-credentials` | `ttl_days` 可为 `1`、`7`、`30` 或 `null`。省略时默认 `1`，每 24 小时计为一天，`null` 表示无限制。返回 `201`、`id`、`created_at`、`expires_at` 和此次签发的 `token`。时间以 Unix 秒表示，无限期凭证的 `expires_at` 为 `null` |
| `GET /api/package-query-credentials` | `items` 返回当前账号的有效凭证 ID 和时间，最多 3 条 |
| `DELETE /api/package-query-credentials/{credential_id}` | 销毁本账号凭证，成功返回 `id` 和 `revoked: true`，可重复调用 |

其他机器可通过可达的 onto-modeling 地址执行弹框生成的 `curl`。查询凭证放在 `Authorization: Bearer ${HUB_QUERY_TOKEN}`，转发到 Hub 时由后端提供建模服务身份。Hub 只允许以下三个接口，并按凭证所属账号的当前包权限返回结果。

- `GET /api/packages`
- `GET /api/packages/{ontology_id}/releases`（正式版本）
- `GET /api/package-metadata/{ontology_id}/changes/{release_id}`

申请、列表和销毁通过 auth-server 已有的 `GET /userinfo` 校验登录身份。Hub 独立校验查询凭证的有效期、吊销状态和当前包权限。越出接口范围返回 `403`，到期或主动销毁后查询返回 `401`。共享权限撤回后，包从列表中移除，对应详情返回 `404`。

查询凭证的有效期独立于登录令牌。改密、删号或统一吊销登录令牌时，应先在 Hub 销毁该账号的查询凭证，或撤回账号的包权限。升级时，同一账号已有多枚有效凭证的，Hub 保留最新签发的一枚。基于旧账号状态接口签发的查询凭证需要重新生成。auth-server 可继续使用现有版本。

## 知识包元数据、版本变化与完整内容

以下接口只查询正式 `release`，不将 `evaluation_snapshot` 混入正式版本链。

| API | 输出 |
| --- | --- |
| GET /api/package-metadata/{ontology_id}/changes | 正式版本分页；版本、发布时间、发布人、上一版、Base、自然语言修改点摘要及结构化统计 |
| GET /api/package-metadata/{ontology_id}/changes/{release_id} | 单个正式版本的同一元数据视图，用于版本关联跳转 |
| GET /api/package-metadata/{ontology_id}/changes/{release_id}/files | 相对上一正式版本的变化文件分页；支持 status=added/deleted/modified、category 和 query 搜索 |
| GET /api/package-metadata/{ontology_id}/changes/{release_id}/file?path=... | 指定变化文件的前后文本、大小、摘要及 unified diff |
| GET /api/package-metadata/{ontology_id}/releases/{release_id}/files | 当前版本完整文件树分页，包含未变化文件；支持 category 和 query 搜索 |
| GET /api/package-metadata/{ontology_id}/releases/{release_id}/file?path=... | 当前版本任意文件的完整原始字节；返回 Content-Length、X-File-Digest |
| GET /api/package-metadata/{ontology_id}/releases/{release_id}/package | 当前版本完整原始 ZIP；返回 Content-Length、X-Package-Digest |
| PUT /api/package-metadata/{ontology_id}/changes/{release_id}/summary | 仅限 modeling 服务回填版本差异摘要（summary_status、summary_source、summary_text、only_if_pending）；默认仅更新仍为 pending 的版本，不覆盖人工摘要 |
| GET /api/package-metadata/{ontology_id}/releases/{release_id}/service-package | 仅限 modeling 后台摘要任务拉取处于 pending 的目标版本或其上一正式版 ZIP；非待生成范围返回 403 summary_task_forbidden |

列表和文件索引使用 offset/limit（默认 20、最大 100），返回 items/total/offset/limit/next_offset。服务端可能返回短页，调用方必须使用响应中的 next_offset 续页，不能按 limit 推算。

变化文件和完整文件树的 `query` 参数用于快速定位文件：最长 128 字符，去除首尾空格后按相对路径进行不区分大小写的包含匹配。搜索在分页前完成，因此不受当前已加载条数限制；onto-modeling 弹框中的搜索框位于类别下拉框右侧，并以 200ms 防抖触发查询。

变化列表的 `published_at` 等于 `committed_at`，`publisher` 来自原版本的 creator；历史缺少 creator 时为 null。`previous_release_id/previous_version` 表示正式版本时间线的上一版，`base_release_id/base_digest` 仍表示内容派生来源，两者可以不同。`previous` 和 `base` 对象分别提供版本、Release ID、包摘要、发布时间和发布人，供调用方展示及跳转；Base 不在当前正式版本记录中时，未知字段为 null，但保留已有 ID 和摘要。首版 previous 字段为 null，全部文件为 added；同版本同摘要的重复发布不新增变化记录。

`summary_text` 搭配 `summary_source`（`manual` / `ai` / `rule`，历史记录默认 `rule`）与 `summary_status`（`ready` / `pending` / `failed`，历史记录默认 `ready`）返回：发布时手填直接随版本保存为 `manual/ready`；选择 AI 生成时先置为 `ai/pending` 并由 modeling 后台异步对比两版差异后回填；跳过或未指定时沿用确定性规则摘要。`iteration_commits` 数组记录当前版本较上一正式版之间的建模迭代 Git 提交集合（每项含 `commit`、`version_label`、`message`、`author`、`source`、`committed_at`，历史旧版或外部导入默认为空数组）。`summary_points` 最多列出 5 个主要修改点，每项含 path、category、status、aspects 和 text。修改 Markdown 时，aspects 来自实际变化的文档标题、元数据或章节；修改 JSON/YAML 时，aspects 来自实际变化的字段路径；脚本等无法可靠判断语义的内容只指出文件，不编造业务含义。`summary` 包含 files、categories 和 affected_categories。Manifest 只有版本号变化时，摘要明确说明知识内容文件无变化。

每个正式版本的归档目录增加 change.json 和 files.json。前者保存上一版关系、摘要和文件索引摘要；后者保存当前及上一版路径并集、变化状态、前后大小和 SHA-256。原 package.zip 和 receipt.json 不变，正文不重复写入 sidecar。sidecar 随每包 Git、备份、恢复和整包删除一起处理。

存量正式版本由后台维护按提交顺序有界回填。回填前查询可临时从不可变 ZIP 计算当前页，不会在查询请求内写存储。记录缺失、损坏或归档异常不能静默变成空摘要；失败返回 503。

文本 Diff 默认单侧最多 1 MiB、20000 行、单行 20000 字符，Diff 正文最多 1 MiB；不可内联时返回 binary_file、invalid_utf8、text_too_large 或 text_too_complex。该限制只用于 Diff 预览，单文件全文和完整 ZIP 不因此截断。

外部只读服务可配置独立 `HUB_METADATA_QUERY_SERVICE_TOKEN`，对应 `metadata_query` 身份。该身份仅允许 `/api/package-metadata` 下的 GET，调用其他 Hub 路径或任何写操作返回 403。它不能替代实际用户身份，也不能使用发布委托。

```http
GET https://service.example.net/api/package-metadata/ontology_demo/changes?offset=0&limit=20
X-Hub-Service-Token: ${HUB_METADATA_QUERY_SERVICE_TOKEN}
Authorization: Bearer ${USER_ACCESS_TOKEN}
```

建模工作台生成的外部查询命令使用 onto-modeling 的服务地址，Hub 可以只在服务网络内提供接口。

## 授权与删除

| API | 输入和行为 |
| --- | --- |
| GET /api/packages/{ontology_id}/authorized-users | 分页返回 issuer、sub、subject_id |
| PUT /api/packages/{ontology_id}/authorized-users | users 数组（1至100项），各项 issuer+sub；全部身份通过格式与可信 issuer 校验后原子增加 |
| DELETE /api/packages/{ontology_id}/authorized-users/{subject_id} | 幂等撤销，最后一人返回 409 last_authorized_user |
| DELETE /api/packages/{ontology_id} | 整体删除并物理清理当前归档；原授权用户重复调用继续清理，完成后成功 |

所有授权用户有相同权限；Hub 不识别项目角色或授权来源。
目标账号的选择和存在性由调用服务负责。Hub 不查询账号目录、不持有账号管理凭据；操作者仍须通过在线身份验证及包授权检查。账号 sub 应保持稳定且不可复用。
删除先持久化 ACL 和墓碑使访问失效，再物理清理本体归档、资料、Git 历史、暂存及关联请求和委托记录；只有清理完成才返回原成功结构。失败后用同一 DELETE 重试，相同 ID 不可重新创建。独立备份和已安装副本不由本接口删除。建模删除项目默认不调用此接口；用户明确选择同时删除知识包并二次确认后调用。

## 本体共享资料

| API | 输入和输出 |
| --- | --- |
| PUT /api/packages/{ontology_id}/resources/current | 明确选择的资料 ZIP；X-Resource-Generation、X-Resource-Digest；原子全量替换 |
| GET /api/packages/{ontology_id}/resources/current | offset/limit；ontology_id、generation、digest、files、total |
| GET /api/packages/{ontology_id}/resources/current/{file_id} | 当前文件原字节及摘要 |
| DELETE /api/packages/{ontology_id}/resources/current | X-Resource-Generation；推进代次并保留空集合标记 |

只有 modeling 服务可以写或清空，全部服务均可按本体授权读取；包必须已发布。
同代次同摘要幂等、不同摘要冲突，旧代次拒绝。清空也推进代次，旧上传不能复活资料。
资料仅为最新集合，与历史包版本无绑定；包没有资料时返回空清单。
旧项目资料路径、项目删除清理接口和建模权限回调均删除。

GET /api/health 保持原契约：ok、service、free_bytes。
常见错误为401身份无效、404不存在或无权、410已删除、409冲突、422请求错误、503依赖不可用。

发布内容校验失败返回 `code=invalid_package`、`phase=validation`、`retryable=false`，
HTTP 状态通常为 400，大小或数量超限为 413。`message` 提供规则位置、限制和修改建议，
覆盖 ZIP 路径/重复项/加密/完整性/容量、manifest 类型及身份、索引链接、映射结构和运行时绑定。
例如浮点数形式的 schema_version 会提示改为 `schema_version: "0.1"`；
映射 source 的 document_id 会提示移除，并说明仅允许 role、resource、fields。
消息不回显包内值或任意文件名、键名；ZIP 成员按原始目录顺序从 1 编号，
索引文件按非目录文件顺序从 1 编号，对象/字段按出现顺序从 1 编号，sources 使用从 0 开始的下标。
YAML/JSON 语法错误在可用时返回从 1 开始的行列号。每次返回首个失败项，修复后重试。
mapping_update 越界仍返回 409、`mapping_scope_violation`，并区分缺少映射、
manifest 非版本字段变化和其他知识文件变化。请求体限额在 multipart 解析前检查，
其 413 `error` 消息包含完整请求体字节上限，需要为 multipart 头预留空间。

## 列表查询与后台维护

`GET /api/packages` 的每条摘要增加 `latest_release_version`，值与该条 `version` 相同。
正式版本优先；仅有评测快照时两者均为快照版本号。新增字段计入现有分页条目大小限制。

包列表和指定包版本列表只读取已提交记录，不获取存储排他锁、不同步恢复或校验 ZIP、回执、资料。
允许稍早结果及扫描期间新提交的记录，不提供跨文件或跨页的事务快照。首次发布中断时包可能暂不可见。
并发删除导致文件消失时跳过；指定包不存在或无权访问返回 404，原授权用户查询已删除包返回 410。
查询必需的 JSON 损坏、结构异常或磁盘读取权限故障返回 503；归档完整性由后台和原有下载等路径检查。

响应发送后通知独立后台维护线程。任务触发合并并跨进程去重，维护继续使用存储排他锁；
锁忙时延后重试，不阻塞列表。`HUB_MAINTENANCE_INTERVAL_SECONDS`（默认 60 秒，必须大于 0）
控制周期维护及两轮维护的最小间隔。后台失败不改变已返回的响应，后续周期重试；启动恢复保持原有行为。

包摘要 `GET /api/packages/{ontology_id}`、版本详情
`GET /api/packages/{ontology_id}/releases/{release_id}` 也使用上述只读路径，
不获取存储排他锁，不在请求中执行恢复或归档检查。详情返回已提交回执，不保证 ZIP 此刻完好。
下载 `GET /api/packages/{ontology_id}/releases/{release_id}/package` 不执行全库恢复，
只打开目标 ZIP，在同一文件句柄上校验摘要及大小后回到开头发送，保持原响应头。
缺失或损坏的目标归档返回 503；若已观察到包删除状态则沿用权限及 404/410 规则。
正常结束、发送失败或请求取消均关闭句柄。三条路径响应完成后沿用已有后台维护通知。

## 发布质量证据与推荐版本

| API | 输入和输出 |
| --- | --- |
| POST /api/packages/{ontology_id}/releases/{release_id}/quality-evidence | 仅 evaluation 服务直接登录且拥有包权限可写；仅允许正式版本且 package_digest 必须与回执一致；递增 revision 原子落盘于 `evidence/{release_id}/{revision}.json` |
| GET /api/packages/{ontology_id}/releases/{release_id}/quality-evidence | 可选 `?revision=N`，默认最新；有包权限（含授权委托）可读 |

`GET /api/packages/{ontology_id}/releases` 每项附带 `gate`（`{decision, evidence_revision}` 或 `null`）；证据缺失或损坏时视作无证据。
`GET /api/packages/{ontology_id}` 额外计算并返回 `recommended_release_id` 与 `recommended_override`（按提交时间取最新一条最新证据结论为 `pass`、`approved` 或 `override` 的正式版本）。
