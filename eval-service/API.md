# Evaluation API

## Mapping 草稿与试查

Neo4j 问答评测（查询已有数据、导入业务数据）在 `POST /package-preparations` 必须提供 `mapping_id` 或有效的 `draft_id` 与 `draft_revision`，缺少时返回 422 `mapping_required`。导入时仍核对实际表头。仅当冻结输入中某个可选非主键字段转换后全部为 null，评测服务才会在创建问答执行上下文时传递对应的 `empty_import_fields`，无需前端提供。此信息不改变 Mapping 内容或版本。

`PATCH /mapping-families/{id}` 接受 `name`、`description`、`revision`。修改整组展示信息，不修改版本号、字段内容或历史运行快照；同名、并发修订冲突或发布进行中返回 409。已发布版本通过 Hub 独立目录信息展示新名称。

`GET /mapping-families` 分页读取本人的 Mapping 目录。`POST /mapping-drafts` 新建时传 `family_name`、可选 `description`、稳定 `request_id`、`package_ref` 和 `schema_source`；同组新草稿传 `family_id`，从发布版续编可带 `parent_mapping_id`。`version_label` 是组内版本，不是知识包版本。

`GET /mapping-families/{id}/removal` 预览草稿数、版本总数、待撤回数、选用空间及确认指纹。`DELETE /mapping-families/{id}?fingerprint=…` 复核版本、草稿及选用状态；有占用、试查中或状态变化返回 409。确认后整组撤回、移出目录、删除草稿并释放名称，保留审计与历史评测快照。空目录兼容原无参数删除。

`GET /workspace-connections` 汇总可管理空间中已授权的连接，`incomplete` 表示部分来源读取失败。引用只提交 `workspace_ref` 五个标识字段。`GET /connection-schemas` 返回扩展直连表单。独立连接使用 `mode=connection`；PostgreSQL 使用 `purpose=search`，MindsDB、HugeGraph、Neo4j 支持区分 `business` 和 `search`，API 网关、DataAgent 使用业务方式。`POST /data-source-tests` 不保存配置。DataAgent 不接受 Mapping，MindsDB 业务原生问答可不选 Mapping。评测准备的 `execution_kind` 仅接受 `qa`（默认）。

`GET /mapping-drafts` 的摘要包含 `data_source_id` 和 `data_source_revision`。按知识包、正式版本、数据源及其修订定位可继续编辑的草稿。`revision` 用于并发校验，不是用户保存次数。保存字段或绑定后以服务端返回的新修订为准，旧试查不再有效。

`PATCH /mapping-drafts/{id}` 的 `set_column` 允许在已选资源中指定候选列表外的合法字段名，保存时同步更新字段映射和来源列，不修改数据源。试查按最新可发现结构核对已保存的映射，不自动改绑。`checks.trial.code=schema_mismatch` 时通过 `problems` 返回最多 20 项 `object/field/table/column/kind`，保留手填值供修正或重试。发布仍核对试查通过时的结构、修订和内容摘要。

`POST /mapping-drafts/{id}/checks` 提交 `revision`。Neo4j 导入模式校验上传数据及 Mapping，只读检查目标库连接，不写图、不要求额外确认；通过不代表已完成正式导入或验证写权限。返回 202 只表示已受理，轮询草稿的 `checks.trial` 读取结果；处于 `pending` 时可调用 `POST /mapping-drafts/{id}/checks/{check_id}/cancel`。新版页面不提交试查参数，评测服务不转发用户样本值。接口适配器从只读操作目录选取可满足的必填组；不能自动填充时报告 `trial_input_required`，不回显参数。校验通过后 10 分钟内可以发布；消费侧需针对实际目标重新试查并显式确认，不能复用评测回执。

选择评测任务时，前端分页读取 `GET /runs?run_type=data&ontology_id=…`，核对正式版本、来源与修订、映射快照、状态和严格通过率。选择后调用 `POST /mappings/{mapping_id}/verify`，仍只提交 `run_id`。服务端复核执行回执与逐对象字段证据；证据不完整时返回 422 `evidence_mismatch`，不会因为页面列出了该任务就直接授予“已验证”。

## 通用约定

前缀 `/evaluation/api`。除 health、client-config、账号登录/刷新及受 scene 凭据保护的 NL2SQL 外，均要求 `Authorization: Bearer <access-token>`；`/internal/feedback-signals` 另须消费服务凭据。身份在线验证并按 issuer/subject 隔离；不接受建模项目归属或请求体 owner。

上传数据存储设置：`GET /dataset-settings` 返回 `editable/configured/message`；仅管理员还可读取 `host/port/user/query_url/password_set/revision/source/query_auto`，始终不返回密码。`PUT /dataset-settings` 和 `POST /dataset-settings/test` 仅管理员可用，请求为 `host/port/user/password`，可选 `query_url` 留空时自动使用部署默认入口；密码留空仅在连接身份未变化时沿用。同一连接保存时保留原连接参数（包括 TLS）。保存加密配置并立即用于新任务，测试创建并清理合成临时数据库，不保存配置，不验证 Consumer 网络。查询入口须为 HTTP(S) 基础地址，不含账号、查询参数或片段；支持自定义网关路径。已有任务保留数据库目标；同一 MySQL 连接可使用更新的密码，且任务首次通过 Consumer 探测前可随恢复修正查询入口。配置缺失返回 `dataset_unconfigured` 或 `dataset_query_unconfigured`（409）；导入连接或写入失败返回 `dataset_import_failed`（503），查询入口探测失败返回 `dataset_query_unavailable`（任务中断原因），不回显驱动异常。

创建上传数据评测前校验配置并冻结连接；导入前保存本轮绑定，内置查询和删除使用同一绑定。`source` 内部快照不返回客户端。升级前没有绑定的已导入任务继续使用部署 MySQL 配置。Neo4j 空主键返回 `graph_key_missing`（422），`details` 包含对象、主键字段和最多 10 条 `{data_row, fields}`，不包含数据值。

| 接口 | 行为 |
| --- | --- |
| `GET /health` | 活性，不代表依赖就绪；允许任意来源读取 |
| `GET /client-config` | 可向评测页面交接登录的建模来源列表 |
| `GET /session` | 当前主体键、user（从已验证 userinfo 取得的 username / role）、当前用户生效的非敏感 Judge 配置（含 source：personal / settings / deployment / disabled）、独立的 judge_configured 标记，以及是否开启消费反馈 feedback_enabled；用户名仅供当前会话展示，不写入任务归属或存储 |
| `GET /judge-settings` | 默认 Judge 配置的来源（页面配置或部署配置）、模型、配置版本及 enabled（默认配置是否对用户启用）；管理员额外可见网关地址和是否已配置 Key，从不返回 Key |
| `PUT /judge-settings/enabled` | 仅管理员；`{"enabled": bool}` 启用或停用默认配置，不改变配置版本。停用后没有个人配置的用户生效来源为 `disabled`，新建轮次返回 judge_default_disabled（409），其排队及进行中的轮次停止判分；重新启用后可恢复。NL2SQL 不受影响 |
| `PUT /judge-settings` | 仅管理员；base_url、model、可选 api_key。默认配置由管理员维护，网关可以是内网地址。保存后替换部署配置，Key 加密存储；网关不变时 api_key 留空沿用原 Key，更换网关须重填。值不变时保留配置版本，否则生成新版本，排队及进行中的轮次随之停止判分 |
| `DELETE /judge-settings` | 仅管理员；删除页面配置，恢复部署配置 |
| `POST /judge-settings/test` | 仅管理员；用提交的值执行与轮次预检相同的结构化判分检查，不保存。网关认证、权限、接口、限流、超时、协议错误返回对应安全提示；模型 Key 的 401/403 映射为 422，避免误触发用户登录失效 |
| `GET /judge-settings/me` | 任意登录用户；返回 `personal`（本人个人配置的网关、模型、配置版本、是否已配置 Key，未配置为 null）与 `active`（本人新轮次将使用的配置来源、模型、版本、是否完整），从不返回 Key |
| `PUT /judge-settings/me` | 保存本人个人配置，覆盖默认配置，只影响本人新创建的轮次；api_key 留空仅沿用本人同一网关的已存 Key，不借用默认配置的 Key；值不变时保留配置版本。网关指向本机或内网地址时返回 judge_gateway_internal（422），`EVAL_JUDGE_ALLOWED_HOSTS` 中的主机和部署配置的判分主机除外；测试和每次调用前同样校验 |
| `DELETE /judge-settings/me` | 删除本人个人配置，恢复使用默认配置 |
| `POST /judge-settings/me/test` | 任意登录用户；测试提交的个人配置，不保存，错误映射同上 |
| `POST /auth/login`、`/auth/refresh` | 直连统一账号，响应不缓存；不保存用户令牌 |
| `GET /packages`、`/packages/{id}/releases` | 当前用户 Hub 包及正式版本列表 |
| `GET /packages/{id}/releases/{rid}` | 精确版本回执，用于跳转到历史版本 |
| `GET /packages/{id}/releases/{rid}/solver-operations` | 该版本启用的求解操作：solver_key、title、decision_model、profile_id、contract（`profile.v1`、`decision.v2` 或两者都声明的 `dual`）、objectives（decision.v2 契约的目标声明：metric、sense、precision、rounding、unit、label）、golden_case_count、input_schema（不超过 16 KiB，超出时只给 input_schema_truncated；decision.v2 操作优先读集中式 `solver/<key>/03-contracts-and-templates/input.schema.json`，兼容旧版 `operations/<key>.input.schema.json`）；最多 64 项，供编辑求解验证集 |
| `GET /packages/{id}/releases/{rid}/solver-golden-cases` | 该版本 decision.v2 操作的包内金标（优先读集中式 `solver/<key>/05-golden-tests/*.yaml\|yml\|json`，兼容旧版 `tests/solver/<key>/*.yaml\|yml\|json`）转成的求解验证用例：request 作为 arguments，expect 原样保留，合成快照与 params 不带入；最多 20 条，跳过的文件在 skipped 里给出原因 |
| `GET/POST /eval-sets`、`/data-sources`、`/solver-sets` | 用户定义列表和创建。图直连列表返回 `graph_scope` 四个隔离字段和值，兼容字段 `workspace_id` 不代表独立 Mapping 问答的执行空间。 |
| `POST /workspace-graph-scope` | 提交完整 `workspace_ref`，按当前用户权限、用途和修订号读取来源图连接，仅返回实际生效的两组字段和值。来源变化返回 409。 |
| `GET/PUT/DELETE /eval-sets/{id}`、`/data-sources/{id}`、`/solver-sets/{id}` | 读取、带 revision 更新、删除定义；不改历史快照。数据源读取额外返回 connection_view、secret_configured 和 inputs 文件元数据，不返回凭据值 |
| `POST /data-source-tests` | provider 为 nl2sql_http 或 nl2sql_template，connection、可选 data_source_id；使用固定 SELECT 1 测试连接，返回 success、message、tested_at，不保存配置 |
| `GET /workspaces` | 列出当前用户独占且可用于评测的 Consumer 工作空间，返回 ID、名称和创建时间 |
| `POST /workspaces` | 显式创建用户管理空间，传 name、request_id 和可选 id。未填 id 时按名称分配可用 ID。相同创建请求可安全重试，返回 ID、名称和创建时间 |
| `GET /workspaces/{id}` | 校验指定空间。无数据源评测传 ontology_id，同时校验所选包在该空间没有已配置的连接 |
| `PUT /data-sources/{id}/scope` | 兼容旧连接的局部更新：revision 及 Neo4j 四项隔离配置或 NL2SQL 的 evaluation_workspace_id。其余配置与凭据不变。动态连接及引用不适用。数据源表单通过 POST/PUT 随连接保存。 |
| `POST /data-source-previews` | data_source_id、package_ref；只读预览对象绑定、实体实例与关系数量、缺失列、警告和截断标志；不发布或写入外部数据 |
| `POST /graph-import-checks` | data_source_id、package_ref、可选 preparation_id；只读检查 Workspace 与 Ontology 同时匹配的节点、范围内关系和跨范围关系，返回 id、scope、计数、expires_at、import_state；启动用检查必须绑定 preparation_id |
| `POST /inputs` | multipart file，CSV/XLSX，返回受控句柄和摘要 |
| `GET /inputs/{id}` | 当前主体上传文件的元数据，不返回内容 |
| `POST /package-preparations` | request_id、package_ref、可选 data_source_id；冻结本轮映射和来源，不发布派生快照。引用工作空间或使用独立映射时传 execution_kind 和适用的 mapping_id 或 draft_id、draft_revision。无数据源和求解直连按原流程绑定 workspace_id；求解传 run_type=solver。 |
| `GET /package-preparations/{id}` | 状态、固定包引用及有界映射预览 |
| `POST /package-publications` | request_id、preparation_id；仅重放已登记且内容一致的历史请求，新请求返回 410，输入变化返回 409 |
| `GET /package-publications` | 分页查询本地发布任务及 Hub 回执 |
| `GET /package-publications/{id}` | 本地持久发布任务状态；任务 ID 可由发布查询列表获得 |
| `POST /runs` | request_id、preparation_id、可选 run_type（`data` 默认，或 `solver` 求解验证）。数据评测需 eval_set_id、可选 eval_set_revision；求解验证需 solver_set_id、可选 solver_set_revision，见下文“求解验证”。Neo4j 导入还需 graph_check_id，存在旧数据时必须显式传 replace_existing_graph=true。可选 concurrency（同时发送给 consumer 的问题数；数据评测 1 到 16、默认 4，求解验证 1 到 4、默认 1）与 model_profile_id（`global:<id>` 或 `user:<id>`，consumer 全局模型池或当前用户个人模型池中已启用的模型，留空用 consumer 默认模型）。同账号同知识包的重复活动任务、版本冲突和缺少确认在创建前拒绝。执行名额不足或共享资源暂不可用时返回 202 并排队，等待队列也满时返回 evaluation_queue_full（409）；新任务向 Consumer 传固定的知识包 ID 和版本。所选模型在执行时已停用则轮次中断并提示 model_unavailable |
| `GET /task-capacity` | 返回全服务 `running`（已占名额）、`limit`、`queued`、`queue_limit`、`reconciling`（待对账占用名额），以及本人的 `mine.running`、`mine.queued`。共享用例额度由 `cases.in_flight`、`cases.limit`、`cases.waiting_tasks` 表示。已进入执行流程但等待第一个可用用例名额的任务含 `case_wait.reason=case_capacity`。排队任务的列表和详情返回 `queue.position`、`queue.since`（Unix 秒）、`queue.reason`（capacity / workspace / graph）。 |
| `GET /consumer-models` | consumer 全局模型池和当前用户个人模型池中已启用的模型（合计最多 100 个），字段 id、name、model、provider、is_default、scope（`global` 或 `user`）；consumer 不可用时返回 `available: false`，新轮次使用 consumer 默认模型 |
| `GET /runs`、`/runs/{id}` | 摘要、进度和统计；`summary.score` 为报告口径的得分（通过 1、部分通过 0.5，只算有效判分的用例，没有有效用例或反馈轮次为 null），`summary.strict_pass_rate` 为通过 ÷ 全部用例（页面称“通过率”），`judged_pass_rate` 保留兼容、页面不再显示；列表按 offset 分页，可选 limit（1 到 20，默认 20），可选 ontology_id 只列该知识包的执行记录；`origin=consumer_feedback` 加 ontology_id 列出该包的消费反馈轮次（须在 Hub 上能看到该包）。每项带 `origin`（evaluation / consumer_feedback）和 `optimization`（建模处理进展，见下文）；反馈轮次另带 `feedback`（统计、问题簇、用户建议）。新任务保留 eval_set_id、eval_set_name、data_source_name、created_at、started_at、updated_at、finished_at。`base_ref` 为用户选择的发布版本，`package_ref` 为实际运行的包（mapping 变化时为评测快照）；本字段之前创建的任务由其准备记录补出 `base_ref`，仅用于返回，不改写已存记录 |
| `GET /modeling-projects` | 重复的 ontology_id，每次 1 到 20 个；以当前用户登录向建模服务查询关联项目名称，仅供展示、不落盘。返回 `available` 与 `items[{ontology_id,projects,total}]`，每包最多 5 个名称；建模不可用或拒绝时返回 `available: false`，不报错 |
| `GET /runs/{id}/results` | 有界分页用例摘要。执行异常和判分异常用 `error` 返回原因（message 最多 256 字符）。回答待核实的用例可带 `answer_admission`，其中 `status` 区分 `missing_input`、`unnecessary_clarification`、`incomplete` 和 `unverifiable`，`reason` 提供原因。评测收到 Consumer 的人工等待终态时进入待核实。`SESSION_PREPARE_FAILED` 会换新会话重试 |
| `GET /runs/{id}/results/{case_id}/answer` | 单用例完整答案、判分、改判历史及未获得答案时的完整原因（不超过 1000 字符） |
| `GET /runs/{id}/results/{case_id}/evidence` | 从 consumer 按需读取有界执行事件索引，不复制完整工具报文；反馈轮次没有 consumer 运行，返回 unavailable |
| `GET /runs/{id}/report` | 可重建的统计投影、包与问答模型快照。`model.parameters` 记录轮次生效的 temperature、max_tokens、timeout（秒）和采样参数，未指定的 top_p、seed 为 null（N/A）。单次请求的输出上限可能随剩余上下文缩减。`model.revision` 仅根据所选模型的标识、供应商、模型名和生效参数计算。新轮次需先升级 Consumer 的 `POST /agentic/internal/evaluation/model-snapshot` 接口。旧轮次恢复仍校验原模型列表摘要，不回填历史参数。 |
| `POST /runs/{id}/cancel`、`/resume`、`/credentials` | 取消意图、对账恢复或更新内存授权；反馈轮次返回 not_applicable（409）。恢复后返回加入原调度的轮次，可能先排队。未发往 Consumer 的排队任务可立即取消。与 `POST /runs` 一样可带请求头 `X-Refresh-Token`（不超过 8 KiB），执行引擎只在内存中保存，用于 access token 到期前自动续期；登录失效时轮次以 `login_expired`（401）进入待授权 |
| `POST /runs/{id}/results/{case_id}/override` | verdict、reason、revision；保留审计，不允许无答案或活动任务改判；求解验证返回 override_unsupported（409）。改判只重建报告，优化建议标 `suggestions_stale`，用户点“重新生成”时才重跑。反馈轮次在待负责人确认时可改判，可带 reference（≤4000 字）补标准答案，判为 pass 即“用户误判”，不进入优化建议；改判后该轮优化建议立即重新生成；已提交交付且建议正在生成时返回 invalid_state（409） |
| `DELETE /runs/{id}` | 删除评测记录并清理自有资源，清理任务可重试。反馈轮次封板后可删除，其问题簇回到就绪并进入下一个反馈轮次。已结束（completed / cancelled / failed）可删除；interrupted / waiting_auth 在没有 executing / unknown 用例时可删除；执行中或仍有未对账提交返回 run_active（409），须先停止评测 |
| `GET /package-tasks` | 按知识包合并的任务列表：每个知识包的最新一次执行、执行次数及是否有执行中的评测，按 offset 分页；`origin=consumer_feedback` 列出调用者在 Hub 上能看到、且有反馈轮次的知识包，每项带 `awaiting_review`（待负责人确认的轮次数）、`awaiting_cases` / `awaiting_suggestions`（这些轮次中的问题数和用户建议数）、`awaiting_since`（其中最早的创建时间）、`collecting_clusters`（正在收集的问题簇数）、`handed` / `handed_since`（已交付、建模还没处理且没有被后续交付带上的交付次数及最早时间）、`status`（pending / delivering / notified / failed / collecting / done / idle）、`suggestions`（待确认部分的优化建议：generating / ready / failed）、`latest_result`（最近一次建模回写，不含随其他交付一起记录的）、`total_cases` / `total_suggestions`、`last_received`。请求带 `X-Refresh-Token` 时，对待负责人确认、还没有优化建议的反馈轮次，用调用者的登录在后台生成（判分模型为默认配置） |
| `GET /package-evaluations` | ontology_id；每个发布版本最近一次已生成报告的数据评测 `releases` 与求解验证 `solver_releases`（各最多 100 个版本，条目带 run_type，求解验证另带 solver_summary）及该知识包执行中的评测（active 带 run_type），供建模服务对账；`owner` 为调用者的所有者标识，与完成通知中的 owner 相同，建模服务据此按用户存放评测状态。每条带 `origin`、`optimization`；`origin=all` 时 `releases` 另含每个版本最近一个已确认的消费反馈轮次 |
| `GET /runs/{id}/artifacts`、`/runs/{id}/artifacts/{name}` | 报告与优化建议的状态、建模通知投递状态；name 为 report.md、answers.json、context.json、suggestions.md，只返回当前修订，响应头带 `X-Artifact-Revision` 与 `X-Artifact-Stem`。状态中的 `carryover` 为本轮文件带上的历史轮次（见下文“建议拼接”），没有时为 null；拼接前的本轮建议只在内部保存，不能下载 |
| `GET /runs/{id}/carryover` | 本轮文件带上的历史轮次（`preview=false`）；反馈轮次待负责人确认时，返回现在确认会带上的轮次（`preview=true`）。`carryover` 含 `rounds[{run_id,version,handed_at,cases,items,legacy}]` 与 `slid_out[{run_id,version}]`，没有时为 null |
| `POST /runs/{id}/artifacts/regenerate` | 已停止且有用例结果的任务重新生成报告与优化建议，修订号加一；执行中返回 run_active（409）。可带 `X-Refresh-Token`，排队中的优化建议到期前自动续期。反馈轮次收集中时先封板；用调用者登录读取知识包生成建议，判分模型为默认配置；版本未发布到 Hub 时返回 release_unpublished（409） |
| `POST /runs/{id}/notifications/retry` | 立即重发该任务最新一条完成通知（含已被拒收和已失败的），重新计数；已送达的只返回状态；未配置通知凭据返回 notification_disabled（409）。反馈轮次待负责人确认时，请求体 `{"decision":"confirm"}` 确认并通知建模（向 Hub 查出该版本的 release_id），`{"decision":"dismiss","reason":"…"}` 驳回。确认时若优化建议还没生成或已过期，先重新生成并在 `optimization.handover` 记下交付请求，返回的状态仍为 `awaiting_review`；同一知识包所有提交了交付的轮次都生成完后，按收到先后自动交付。交付时若有同一知识包已交付、建模还未处理的反馈轮次，报告、回答、上下文和建议拼接后以新修订重写，再通知建模 |
| `POST /runs/{id}/modeling-result` | 建模回写处理结果：request_id、outcome（done / failed / resolved）、done 时 release_id、可选 note（≤2000 字）。done 时用调用者登录向 Hub 核对版本存在且不是被评测的版本（release_not_found / same_release，422）；resolved 表示建模核对后最新版本已不存在这些问题、没有发布新版本，可带核对的版本 release_id（可以就是被评测的版本，同样向 Hub 核对存在），与 done 一样记为 `modeling_done`；轮次须已交给建模（invalid_state，409）；同一 request_id 重试返回原结果。本轮推送带上的、仍待处理的历史轮次记为同样的结果（`result.via` 为本轮 ID，note 注明“随某轮一起处理”），重试时补齐未完成的部分。只记录，不触发评测 |
| `GET /internal/feedback-signals/health` | 消费侧连通性检查：令牌要求同 `/internal/feedback-signals`；先校验服务令牌（不符 403 `service_forbidden`，此时不调用账号服务），再校验用户令牌（无效 401 `invalid_identity`，需先改密码 403 `account_action_required`，账号服务不可用 503 `dependency_unavailable`）；反馈接收关闭时也返回 200，`feedback_enabled=false`；返回 `status`、`feedback_enabled`、认得的信号格式 `accepted_schemas` 和 `server_time`（UTC）；不加跨域头 |
| `POST /internal/feedback-signals` | 消费推送反馈：`Authorization` 为提交者的用户令牌，`X-Eval-Service-Token` 为消费服务凭据（`EVAL_FLYWHEEL_SERVICE_TOKEN`，错误返回 service_forbidden 403）。请求体 `{"schema":"consumer-feedback-signal-batch.v1","signals":[…]}`，每批 1–50 条 FeedbackSignal v1（未知字段忽略，单条 ≤256 KB）。返回 202 与逐条 `accepted` / `duplicate` / `rejected`（schema_invalid、actor_mismatch、signal_too_large）/ `conflict`（payload_mismatch）。`EVAL_FEEDBACK_ENABLED` 未开启时 feedback_disabled（503）；用户令牌无效 invalid_identity（401） |
| `POST /delegations` | 建模服务为数据飞轮登记委托：同时带 `X-Modeling-Service-Token` 与用户登录。ontology_id、expires_in（60 秒到 3650 天）、delegation（建模生成的随机句柄，43 到 128 个 URL 安全字符；建模在登记前先记下它，答复丢失时仍能凭它撤销；已登记的句柄不能再次登记，返回 delegation_conflict（409））；可带 `X-Refresh-Token`，评测服务据此换出一份本委托专用的登录，用 `EVAL_ENCRYPTION_KEY` 加密保存，转交的令牌本身不落盘；刷新令牌不属于当前登录账号时返回 identity_mismatch（401）。返回 delegation（即该句柄，服务端只存摘要）、expires_at、login（是否保存了登录） |
| `POST /delegations/current/renewal` | 服务凭据、`X-Evaluation-Delegation` 及登记时同一账号的登录；expires_in。从现在起重新计算有效期，保留已保存的登录 |
| `DELETE /delegations/current` | 服务凭据与 `X-Evaluation-Delegation`；幂等销毁委托及其保存的登录 |
| `POST /runs/{id}/reruns` | request_id（不超过 96 字符，准备请求用 request_id 加 `-prep`）、package_ref、可选 replace_existing_graph 与 graph_confirmation_code。沿用原数据评测的评测集修订、数据源、映射、模型、评分与并发评测同一知识包的另一版本；定义不兼容返回 422，来源漂移或旧任务未固定映射返回 409，不自动改选；求解验证返回 not_applicable（409）。可用用户登录（可带 `X-Refresh-Token`）或委托发起：委托发起时以保存的登录执行，未保存返回 login_missing（401），登录已作废返回 login_expired（401）。Neo4j 导入先检查图范围：`import_state` 为 unchanged 时直接沿用；范围内正是该用户某轮评测导入后的原样数据（图快照与导入回执一致）时自动替换；否则返回 graph_confirmation_required（409，消息含节点与关系数量），提示的 `details.confirmation_code` 是由当时范围内数据算出的确认码；由用户本人用同一 request_id 带 replace_existing_graph=true 与所确认提示的 graph_confirmation_code 确认，委托带 replace_existing_graph 返回 403。确认只删除那次提示显示的数据：缺少确认码或此后范围内数据有变化时再次返回 graph_confirmation_required 与新的确认码，按新的数量重新确认；跨范围关系仍返回 graph_boundary_conflict |

数据飞轮的委托读取不带用户令牌，只带服务凭据与 `X-Evaluation-Delegation`。只有 `GET /runs/{id}`、`GET /package-evaluations`、`GET /runs/{id}/artifacts/{name}` 接受委托读取，并且只能读委托登记的知识包里用户本人的评测轮次，以及该知识包中由本人确认交给建模的消费反馈轮次（`GET /runs/{id}` 与产物，供数据飞轮在用户不在时优化）；`origin=all` 的列表仍不返回消费反馈轮次（要用用户登录向 Hub 核对可见性）。其他接口仍要求用户登录。委托到期由每分钟一次的维护清理；保存的登录每 12 小时或剩余有效期过半时续期，账号服务拒绝续期时删除该登录，后台不再发起评测，委托读取照常。账号服务退出登录时吊销该用户已签发的全部刷新令牌，所以用户在任一设备退出登录、改密码或账号被删除，都会让这份登录作废，用户重新授权后恢复。账号服务不能单独作废某个刷新令牌：销毁委托后，此前若已泄露的副本仍会在其有效期内有效，直到用户退出登录或改密码。

评测停止、人工改判或重新生成后，评测服务按修订号生成报告与优化建议（只保留最新修订）：报告、回答和上下文立即生成，优化建议在单独的队列排队（`artifacts.queue` 为前面还有几个），不会挡住其他轮次的报告。完成后向建模服务 `POST /api/internal/evaluation/notifications` 发送完成通知，服务凭据放在 `X-Evaluation-Service-Token` 头。通知先写入本地发件箱再投递，失败按指数退避重试（最长 1 小时），400/413/422 视为拒收不再自动重试；401/403/404 重试 3 次、其他错误累计 `EVAL_NOTIFICATION_MAX_ATTEMPTS`（默认 30）次后置为 failed，页面提示检查建模地址和通知凭据；建模服务按 run_id 与 sequence 去重。通知只含版本、状态、得分汇总、`origin` 与 `optimization`，不含报告正文，建模服务查看时以用户自己的登录读取。通知带 run_type（data / solver）；求解验证另带 solver_summary（total、passed、failed、first_failure_code、first_failure_message），只生成确定性的修复指引，不排队生成优化建议。反馈轮次在负责人确认后才通知，`owner` 为确认人，且须开启 `EVAL_NOTIFY_FEEDBACK_RUNS`。

`optimization.status`：`awaiting_review`（反馈轮次待负责人确认）、`notified`（已交给建模，评测轮次生成报告后即为此状态）、`modeling_done` / `modeling_failed`（建模回写结果，再次回写时上一次进入 `history`，最多 10 条）、`dismissed`（负责人驳回）。待处理的轮次被较新一轮带上时记 `carried_into`（run_id、at），因文件超过大小上限没有带上时记 `slid_out`，以最近一次推送为准。

建议拼接：建模对每个版本和来源只保留最新一轮。一轮交给建模时（评测轮次生成报告时，反馈轮次负责人确认时），评测把同一来源、同一知识包版本（比较 `base_ref.release_id`，没有时比较版本号）中仍为 `notified` 的较早轮次带上：评测来源为同一用户，反馈来源为已交付的反馈轮次；两种来源、不同版本都不互拼；`modeling_failed` 的轮次不带。不限轮数；从新到旧以最新结论为准，本轮或较新轮次已判定的问题、只归因为运行异常的问题不带。历史问题接在 report.md「逐用例明细」之后并顺延编号，answers.json 同步追加；历史建议放在 suggestions.md「历史未处理建议」一节，不重新调用判分模型。总览、得分和通知 `summary` 只算本轮。任一文件超过大小上限时从最早交给建模的一轮起少带，少带的保持待处理并记 `slid_out`。没有待处理的历史时，四个文件与不拼接时逐字节相同。通知与 `package-evaluations` 只多出 `artifacts.carryover`、`optimization.carried_into` / `slid_out` / `result.via` 等新字段，建模按未知字段忽略。

映射冲突（mapping_conflict，422）的错误带 `details.issues`：最多 20 个与数据表不一致的对象，每项 object、kind（declared_missing / no_columns）、table、candidates、message。

调用 consumer 提问时遇到 429、503、连接超时或失败，按 Retry-After（没有则 5 秒起翻倍，最长 60 秒）重发同一幂等键，最多 6 次；仍失败的用例保留原状态和原因，连续 3 条同类失败才停止提交（dependency_circuit_open）。单题在 consumer 侧 15 分钟未结束时不再等待，结束时仍有未完成用例则轮次中断（cases_unsettled），恢复只处理这些用例。提问和取消请求带 `X-Evaluation-Service-Token`，标记为评测流量。

Hub 查询默认每页 20、最多 100；本地列表每页 20，按 next_offset 翻页。用例列表截短问题/理由，完整答案单独读取。映射预览最多 20 个对象，有 truncated 标志。consumer 单次响应最多 2 MiB、事件索引源最多 1 MiB/输出最多 100 项；超限明确失败，不伪装成完整结果。

两类 NL2SQL Provider 通过 `POST /data-source-tests` 测试当前连接：请求体仅接受 `provider`、`connection` 和可选的自有 `data_source_id`。编辑已有配置时，Token 留空沿用已保存值；地址变化时不能沿用旧凭据。服务向规范化后的地址调用 `POST /api/v1/sql`，请求体固定为 `{"scene":"<当前 Scene>","sql":"SELECT 1"}`，超时 10 秒、响应上限 64 KiB。仅对端明确返回 `success: true` 视为通过；网络或 HTTP 失败返回 `connection_unavailable`（503），业务拒绝或协议异常返回 `connection_test_failed`（422）。错误不回显对端正文、地址或凭据。测试不创建数据源、不保存结构，也不修改配置。

NL2SQL 直连数据评测必须选择已试查草稿或已发布独立映射，忽略旧记录或客户端携带的 `tables` 与旧文件选择；不生成派生评测快照。外部 SQL 导入仍被拒绝。已有 dataset 和 Neo4j 图导入按其数据表生成映射。

Neo4j 和 HugeGraph 查询连接支持 `workspace_property`、`workspace_value`、`ontology_property`、`ontology_value`。Workspace 隔离值必填，查询值为不超过 256 字符的单行文本；默认字段 `d2o_workspace_id` 对应已存在的平台空间时检查访问权限。自定义外部范围依赖图库连接自身权限。Ontology 字段为空时不筛选且不能设置值；仅填字段则随本轮知识包 ID，另填值则固定。Neo4j 导入要求本人独占的普通空间、非空 Ontology 字段且禁止传入固定值。图导入预览最多 100 个对象、100 条关系与 20 条提示，truncated 标记不完整结果。节点实例按主键去重；关系按源 / 目标主键与关联字段统计，预览不提交任何图写入。

生成 mapping 时，新包使用业务对象显式声明的主键；旧包仅兼容可核实的完整主键声明，不根据首列、列名或必填标志推断。复合主键按全部主键列导入；主键列有空值时返回 graph_key_missing（422）。

同一用户、发布包和目标修订复用活动草稿；按当前修订放弃草稿，试查中不能删除。试查通过后可发布，不要求先跑完整评测集。发布和重评重试须复用原 `request_id` 与原参数；已受理请求返回原结果或原运行，同号异参返回 409。新请求重新校验目标和试查状态。

知识检索数据源使用相同的 Mapping 草稿、试查和发布接口，不进入评测任务。发布后在消费端试查并确认选用，使用真实 MCP 客户端查询。

导入完成后在图中的回执节点记录本次数据与映射的指纹及导入后的节点、关系快照（含标签、关系类型与属性的摘要，属性只参与计算，不保存也不返回）。`import_state` 对比准备结果与回执：`empty` 范围为空；`unchanged` 数据、映射与图快照均一致，启动时不删除也不导入；`data_changed` 上传文件变化；`mapping_changed` 文件未变而对象映射或关系变化；`graph_changed` 导入后图数据被增删或属性被修改、出现跨范围关系，或无法确认未被修改；`unrecorded` 范围内数据没有导入回执；`unknown` 检查未绑定准备结果。除 `empty`、`unchanged` 外须确认替换（`replace_existing_graph`），不能沿用图中现有数据。

Neo4j 导入使用配置的 Workspace 值与知识包 Ontology 值同时匹配。导入写入图中的对象名、字段名与主键与 consumer 查询规则一致：语句中一律用反引号引用，可含中文与全角标点，禁止反引号、反斜杠（可能构成 Cypher Unicode 转义）、控制字符与首尾空白，最多 128 个字符；准备评测时即检查，不合规返回 invalid_graph_name（422）并指出是哪一个名称。关系名中的反引号转义后照常导入，含反斜杠、控制字符或超过 256 个字符时返回 invalid_relation_type（422）。Workspace / Ontology 隔离字段仍须为字母、数字、下划线或汉字。`graph-import-checks` 使用固定只读查询，不接受客户端 Cypher，返回值只有范围、计数和受控检查句柄，不返回节点属性或凭据。检查最多 10 万个节点、20 万条关系，有效期 10 分钟；句柄绑定当前用户、准备结果和冻结数据源。存在跨范围关系时拒绝替换，未确认时不删除也不导入。执行前核对图范围指纹，变化时返回 graph_scope_changed 并中断；清理范围内关系、删除节点和导入在同一事务中完成。导入回执与数据同事务保存，恢复先查回执，避免因提交响应丢失再次删除新数据。旧的 eval_<run_id> 图范围保持原样，不纳入配置范围的替换。缺检查、未确认、过期、范围冲突分别返回 graph_check_required、graph_confirmation_required、graph_check_expired、graph_boundary_conflict（409）。


同一图数据范围的活动导入评测互斥，冲突返回 graph_scope_busy（409），提示不暴露其他账号或任务身份。恢复已完成图导入的任务时还会核对当前范围的导入回执；被后续任务替换时要求重新创建评测，避免旧任务继续读取新一轮的数据。

普通请求体最多 1 MiB，数据上传最多 50 MiB，实际接收大小也检查。Hub ZIP 最大 256 MiB、展开最大 1 GiB、成员最多 10000，拒绝路径穿越、符号链接、重复路径及过高压缩比。

错误格式 `code,message,phase,retryable`；依赖原始错误、连接地址和秘密不回显。鉴权失败 401/403，不存在或无权访问本地记录 404，并发或幂等冲突 409，过期 410，超限 413，格式错误 422，依赖不可用 503。依赖的拒绝只按其错误码细分，不转述正文：消费服务因评测工作空间中已有同名但本体 ID 不同的知识包而拒绝安装时，任务以 `package_name_conflict`（409，阶段 `package_install`）中断，提示清理旧知识包或更换评测工作空间后恢复；评测服务不删除用户配置的工作空间中的内容。

准备/发布/启动使用稳定 request_id，同键不同输入冲突；超时沿用原请求。Hub 发布与快照命名空间分开，服务不生成本地成功回执。数据库删除保留请求墓碑，不能通过重复请求重新创建已删轮次。

可选 NL2SQL：`POST /nl2sql/api/v1/query`、`/sql`。请求使用专属 scene HMAC 凭据，不使用用户登录；只允许本轮 eval 库的受限 SELECT、最多 1000 行。连接配置仅作为 consumer 运行设置，不进入 Hub 包。

## 求解验证

求解验证检查固定版本的求解能力能否在 consumer 中跑通，不经 Judge，也不需要判分模型配置。

- 求解验证集（`/solver-sets`）：name 与 1 到 20 条用例。用例字段 id（`^[A-Za-z0-9_-]{1,64}$`，集内唯一）、name（1 到 80 字）、solver_key（`^[a-z][a-z0-9_]{0,31}$`）、arguments（JSON 对象，规范化后不超过 64 KiB）、可选 question（不超过 4000 字）、可选 expected_candidate_count（0 到 100000）、可选 expect（与包内金标的 expect 同形：status 为 feasible 或 infeasible，可选 objectives「指标: 数值」、plan、constraints_ok；期望无解时只能写 status；规范化后不超过 256 KiB）；其他字段返回 case_invalid（422）。
- 启动前校验：版本里有 v1 profile 求解操作时数据源必须是 Neo4j（solver_data_source_unsupported），只有 decision.v2 操作（含双声明）的版本不限数据源类型；版本没有启用的求解操作返回 solver_validation_not_required；用例引用不存在或未启用的操作返回 solver_cases_invalid；有启用操作没有用例返回 solver_cases_incomplete；Neo4j 数据源只连接不导入且图范围内没有节点返回 solver_graph_data_empty（均 422）。
- 用例在轮次中按位置编号（id 为 "0"、"1"…），集内标识保存在 case_id。question 留空时按求解操作与入参生成；expected_candidate_count 留空时，profile 为 `ordered_binary_route.v1` 且 arguments.items 为 1 到 64 项则取 2×项目数，否则不核对候选数。
- 执行：提问时固定本轮激活的知识包版本；安装时 consumer 报告不可用的求解操作，用例直接判为未通过而不提问。每条用例读取一次运行事件（最多 4 MiB），按工具卡名识别求解调用，同一操作多次调用以最后一次为准；入参比对读取 `tool.started` 的入参预览，预览被截断或脱敏时判为 solver_arguments_unverifiable。权威结果且有候选结果引用时读取 consumer `/api/solver/history/{job_id}/candidate-results` 的候选数；decision.v2 的权威结果（`solver.authoritative-result.v2`，status=feasible）没有候选，不读这个接口，方案只能从工具结果预览里取（超出 4 KiB 预览上限时拿不到）。
- 断言顺序与失败码：solver_tool_not_called → solver_arguments_unverifiable / solver_arguments_mismatch → 求解未完成（consumer 返回的码、awaiting_input、solver_timeout）→ solver_authoritative_event_missing / solver_authoritative_event_mismatch → solver_result_not_authoritative → solver_evidence_incomplete → solver_candidate_count_mismatch（或候选结果读取错误码）。不可行结果没有候选时候选数断言视为通过。decision.v2 结果的证据为 job_id、knowledge_revision_id、proof_level、方案与复核产物引用、模型与快照摘要，之后按 expect 依次比对：solver_objective_mismatch（按契约声明的精度与取整比对，与金标一致）→ solver_plan_mismatch / solver_plan_unverifiable → solver_constraints_mismatch。期望 infeasible 的用例以 consumer 的 solver_reported_infeasible 判为通过，求出方案时为 solver_expected_infeasible。
- 结果：用例 judgement 为 pass / fail，带 code；`solver` 字段为公开证据与断言列表，不含令牌与连接信息；`/results` 列表不返回 arguments。报告与修复指引按失败码确定性生成，`suggestions_model` 为空。

### 交付内容与待办展示

- `GET /runs/{id}/delivery?scope=all|own|history&offset=0&limit=20`：沿用轮次权限；返回当前报告修订的交付问题及来源 `source_run_id`，不改写原判分。每页最多 20 条，问题与理由各最多 1000 字符、回答预览最多 2000 字符；完整内容见报告附件。反馈待确认时使用后端拼接、去重和大小限制计算预览，`preview/provisional=true`，其他批次交付或内容更新后可能变化。正式交付内容从已保存附件读取。
- 轮次增加 `delivery`：`state` 为 `none`（无需优化）、`actionable`（有待处理内容）、`diagnose`（需诊断）、`pending`（产物未就绪）、`unknown`（历史证据不足）或 `solver`；`own/history` 分列本轮及历史数量。此字段仅用于展示，不改变建模回写协议；通知状态仍单独读取 `notification`。
- `GET /package-tasks` 增加 `pending_deliveries`、`historical_failures` 和 `history_limited`，汇总最近最多 1000 次评测，已并入其他交付的记录不重复计待办。
- 按知识包查询 `GET /runs` 可指定 `run_type=all|data|solver`，按类型筛选后分页。
- 用户反馈知识包汇总增加 `transport`：分别统计已送达、待同步、同步失败、无需优化的独立交付；`status` 原协议保持兼容，页面结合两者显示。

### 关系结构检查（Issue #367）

`POST /package-preparations`、使用旧准备结果创建 `POST /runs`、包拉取及映射生成均检查原始对象关系。关系名保持读取兼容，自关联允许；重复身份由源对象、关系名、目标对象及两端关联字段组成，只在同一对象文档内重复时报错；源对象和目标对象文档各声明一次视为同一关系，合并为一条。结构错误返回 HTTP 422，`code=EVALUATION_PACKAGE_INVALID`、`phase=package_validation`；`details.problems` 含对象文档路径、行号及原因（最多 100 项），`details.total` 为总数。准备结果中的 `relation_validation` 包含 `rule_version` 和 `package_digest`。该记录仅由服务端生成，不接受客户端声明已校验。

### 查询题执行依据校验（Issue #382）

- 评测集用例可选 `execution_mode`：`auto`（默认，识别明确查数表述）、`business_query`（必须查业务数据）、`reasoning_only`（独立假设或纯规则）。复杂、歧义表述应显式配置；自动识别不是完整自然语言意图分类。创建轮次时冻结 `execution_requirement`，不改问题、参考答案或历史结果。
- 普通数据评测从连续且闭合的消费运行事件保存最多 20 条查询回执。工具输入预览上限为 2000 字符，新轮次的结构化查询结果剔除诊断字段后上限为 4096 字符。Judge 核对查询对象、条件及关键事实时须引用实际成功且完整的回执。Consumer 标明仅诊断字段被脱敏时，业务回执仍可用于核验。旧事件缺少脱敏位置时沿用保守判断。个别回执不完整时，其他完整回执仍可支撑结论。
- Consumer 跳过的字典查询不计入查询成功或失败。被相关性审查跳过的业务查询保留完整诊断供排查，判分时仅向 Judge 提供该次查询及其状态。Judge 根据成功回执和脚本推导核对结论。确认被跳过的查询能提供仍然缺失的必要事实并引用该回执时，本用例记为 `execution_error`，错误码为 `consumer_required_query_blocked`。
- `answer_judgement` 是答案内容原判。`execution_verification.status` 为 `not_required` / `verified` / `missing_query` / `query_failed` / `unsupported` / `unverifiable`。明确答错或漏答保留未通过。缺少必要查询或现有依据不支持结论时判未通过。必要证据不足，无法核实一个可能正确的答案时才进入待人工。脚本推导须核对关键入参来源，数值与参考答案一致也需要查询依据。
- `/results/{case_id}/answer` 返回两种判定和执行要求；`/evidence` 对新轮次返回判分时保存的 `execution` 查询回执，不重新取数。旧轮次沿用事件索引。`summary.execution_unverified`、`execution_failed` 给出计数；manual 与技术异常不进入得分分母，必须同时看有效判分数和全部用例通过率。人工改判仍有审计且保留原执行核验。
- 执行依据问题仅生成诊断说明，不进入自动知识包归因或历史失败项拼接。工具是否注入未由当前事件协议证明，字段 `tool_availability=not_recorded`，不得仅凭工具未调用归责于模型。
- 新建数据评测使用 Judge `rule_version=4`。逐用例传递指定包和版本以及非交互能力，收取结果时核对 Consumer 的 `ontology_selection`。收到回答正文时按实际内容判分。模型明确报告输出截断且缺少判分所需的正文时，可进入待人工。无参考答案或存在明确的输入、交互阻塞时也保留待人工。恢复版本 2 或 3 的在途任务时沿用原判分流程。
