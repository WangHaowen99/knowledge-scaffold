# ontology-package/v1

kb-suite 的本体包登记表（onto-hub）对外提供的接口。调用方是本体包页的插件后端、两个三方智能体的 provider、onto-data。

本体包在 kb-suite 里以 onto-hub 为准：建模发布出来的包、数据映射改出来的修订版，都在这里登记成不可变的版本。消费端只是缓存（见 `consumer-agent/v1`）。

## 1. 名词

| 名词 | 意思 |
|---|---|
| 包 | 一个本体包，例如「换热站运维本体」。ID 形如 `pkg_<12 位>` |
| 版本 | 包的一次不可变快照，号码形如 `1.3.0`。来源有两种：建模发布（`release`）、映射修订（`revision`） |
| 条目 | 包里的一个对象、操作、规则、指标或脚本。ID 形如 `<类型>:<key>`，类型取 `object`、`operation`、`rule`、`metric`、`script` |
| 出处 | 条目依据的资料位置。锚点沿用建模的写法 `file:<资料路径>[#片段]`，onto-hub 负责换算成知识库文档 |
| 当前版本 | 新会话默认使用的版本。已锁定旧版本的会话不受影响 |

### 1.1 版本号规则

- 建模发布：次版本号加一，修订号归零，例如 `1.2.0` → `1.3.0`。包的第一个发布版本是 `1.0.0`。
- 映射修订：修订号加一，例如 `1.3.0` → `1.3.1`。修订版的条目内容和父版本逐字节相同，只有 `mappings/` 不同。
- 映射规则：**补空不改版，改动出修订版**。给原来没有映射的对象或属性补映射，直接记到当前版本，不出新版本；改已有的映射（换关联键、换字段、标为不接数据、删除），必须存成修订版再发布。详见 `ontology-data/v1` §4。

## 2. 通用约定

- 传输：HTTP/1.1，JSON（UTF-8）。包文件下载是 `application/zip`。
- 鉴权：
  - `Authorization: Bearer <服务密钥>`：哪个程序在调用。密钥按环境变量名引用，能力写在部署配置里（`ONTOHUB_KEYS=plugin=ONTOHUB_PLUGIN_KEY:read,write,manage;agent=ONTOHUB_AGENT_KEY:read,write;data=ONTOHUB_DATA_KEY:read`）。
  - `X-Delegation-Token: <委托令牌>`：替谁调用。格式见 `swarm-trust/v1`，`aud` 为 `onto-hub`。
  - 实际能力 = 密钥能力 ∩ 令牌 scope ∩ 用户在这个包上的角色。`ONTOHUB_TRUST_MODE=off|optional|required`，含义和 kb-gateway 的同名开关一致。`off` 时按密钥能力放行，用户取 `X-User-Id`（缺省 `local`）。
- scope（加在 `swarm-trust/v1` §3）：`onto:read`（看包、用包提问）、`onto:write`（构建、发布、改映射草稿）、`onto:manage`（权限、当前版本、删除、发布映射修订）。
- 包上的角色：`asker`（可提问）、`builder`（可构建）、`owner`（可管理）。角色到能力：`asker`→read；`builder`→read、write；`owner`→全部。租户角色 `onto-admin` 管本租户全部包。
- 错误：`{"error": {"code", "message"}}`。错误码：`not_found` 404、`forbidden` 403、`conflict` 409（版本号冲突、乐观锁失败）、`bad_request` 400、`unavailable` 503（上游服务不可用）。
- 分页：`limit`（默认 50，最多 200）、`offset`，响应带 `total`。
- 时间：ISO 8601，带时区。

## 3. 包与版本

| 接口 | 说明 | 上限 |
|---|---|---|
| `GET /v1/packages` | 调用者能看到的包。每项 `{id, name, description, status, current_version, latest_version, versions_count, counts, building: {run_id, progress}\|null, extends: {package_id, version}\|null, access: {role}}`；`status` 取 `building`、`draft`、`published` | 200 项 |
| `POST /v1/packages` | 新建空包 `{name, description?, extends?}`，状态 `building` | — |
| `GET /v1/packages/{pid}` | 包详情，另带 `settings`（见 §8） | — |
| `PATCH /v1/packages/{pid}` | 改 `name`、`description`；带 `If-Match: <revision>` | — |
| `DELETE /v1/packages/{pid}` | 删除全部版本，再请 onto-data 删掉这个包的映射（ontology-data/v1 §4.3），onto-data 没部署或没删成只记日志。有会话锁定任一版本时回 409 `conflict`，`detail.locked_sessions` 给出数量 | — |
| `GET /v1/packages/{pid}/versions` | 版本列表，新的在前。每项见下 | 200 项 |
| `GET /v1/packages/{pid}/versions/{ver}` | 版本详情 | — |
| `GET /v1/packages/{pid}/versions/{ver}/package.zip` | 版本的包文件（ontology-package 0.1/0.2，`mappings/object-data-mappings.json` 由 onto-hub 按 §3.2 生成）。响应头 `X-Package-Digest: sha256:<hex>` | 64 MB |
| `POST /v1/packages/{pid}/versions` | 只给 onto-hub 内部和管理员用：登记一个版本 `{kind: release\|revision, parent?, zip_url\|upload_id, origin}` | — |

`building` 只在一个建模 run 进行中时有值：run 结束（完成、失败、取消）就清空；onto-hub 重启时还没结束的建模 run 记为失败，它占着的包在启动时清空 `building`。

版本对象：

```json
{
  "version": "1.3.0", "kind": "release", "parent": "1.2.0",
  "origin": {"kind": "modeling", "workspace_id": "mw_…", "release_ref": "…", "run_id": "run_…"},
  "created_at": "…", "created_by": {"id": "u1", "name": "…"},
  "digest": "sha256:…", "is_current": true,
  "counts": {"objects": 18, "relations": 24, "operations": 11, "rules": 13, "metrics": 6, "scripts": 7},
  "health": {
    "provenance": {"with": 50, "total": 55},
    "mapping": {"mapped": 12, "total": 18, "pending": 2, "skipped": 0},
    "eval": {"score": 88, "cases": 36, "failed": 4, "at": "…", "previous": 86} 
  }
}
```

- `health.mapping` 按**属性**计数（`total` = 所有对象的属性数之和），由 onto-data 提供，见 `ontology-data/v1` §5。
- `health.eval` 没评测过时为 `null`；有值时带 `evaluation_id`。
- 新登记的版本（发布版和映射修订版）自动成为当前版本。

### 3.2 包内的映射文件

onto-hub 生成的 `mappings/object-data-mappings.json` 只写「对象 → 数据网关资源」，不写表和字段：每个有映射的对象 `{"provider_alias": "data", "resource": "<对象 key>", "primary_key": [...], "fields": {<属性 key>: {"source": <属性 key>, "type", "required": false}}}`。表、字段、关联键只在 onto-data 里，经数据网关的目录按版本发布（`ontology-data/v1` §6）。所以「补空」不需要重新导入包。

## 4. 概览

`GET /v1/packages/{pid}/versions/{ver}/overview`

```json
{
  "counts": {…}, "health": {…},
  "todos": [
    {"kind": "no_provenance", "count": 5, "goto": "lineage"},
    {"kind": "unmapped_objects", "count": 3, "goto": "datasource"},
    {"kind": "pending_mappings", "count": 2, "goto": "datasource"}
  ],
  "usage": {"locked_sessions": 1, "questions_7d": [5, 7, 4, 8, 6, 3, 9], "questions_7d_total": 42,
            "agents": [{"id": "kb-consumer", "name": "消费"}]},
  "eval": {"score": 88, "cases": 36, "at": "…", "previous": 86, "failed": 4} ,
  "diff": {"against": "1.2.0", "changes": [ {见 §7 的变更项，最多 20 条} ], "total": 5},
  "sources": [
    {"kind": "kb", "kb_id": "…", "name": "换热站运维知识库", "documents": 18},
    {"kind": "upload", "name": "上传资料", "documents": 2},
    {"kind": "connector", "connector_id": "…", "name": "运行数据库", "tables": 5}
  ]
}
```

## 5. 图谱、条目、文件

| 接口 | 说明 | 上限 |
|---|---|---|
| `GET …/versions/{ver}/graph?center=<条目ID>&mode=two_hop\|all&types=object,operation,rule,metric,script` | 节点 `{id, type, key, label, attributes_count}`；边 `{source, target, kind: relation\|reference, label, direction: out\|in}`。`relation` 是对象之间的关系（取自对象文档的「# 关系」表或「关联对象」）；`reference` 是操作、规则、指标、脚本对对象的引用（`uses.objects`）。不给 `center` 时取关系最多的对象作中心。`two_hop` 时只给中心节点、一跳邻居、每个邻居最多 1 个二跳节点和引用中心的条目，节点带 `hop: 0\|1\|2` | `all` 时 500 节点 |
| `GET …/versions/{ver}/entries/{entry_id}` | 条目详情：`{id, type, key, title, path, aliases[], summary, attributes: [{key, name, type, unit, mapping: {connector_id, connector_name, table, column, status}\|null}], relations: [{label, target, direction, join?: "src_col → dst_col"}], referenced_by: [{id, type, title}], uses: [{id, type, title}], sources: [见 §6 出处项]}` | 属性 100、出处 20 |
| `GET …/versions/{ver}/files` | 文件树 `{path, kind: dir\|file, size?, count?}`，按包内目录 | 2000 项 |
| `GET …/versions/{ver}/files/{path}` | 文件原文 `text/plain; charset=utf-8`，响应头 `X-Entry-Id`（是条目时） | 1 MB |
| `GET …/versions/{ver}/search?q=` | 按标题、别名、正文搜条目和文件：`{items: [{kind: entry, id, type, title, snippet?} \| {kind: file, path, title}], total}` | 50 项 |

## 6. 血缘

| 接口 | 说明 |
|---|---|
| `GET …/versions/{ver}/lineage?filter=all\|no_provenance&source=<来源 ID>` | 左列来源组 `[{id, kind: kb\|upload\|connector, name, kb_id?, documents?, tables?, items: [{id, title, kind: pdf\|doc\|xls\|…}]}]`（来源组见下）；右列条目组 `[{type, count, entries: [{id, title, sources_count}]}]`，外加 `no_provenance: {count, entries}`；`links: [{source_doc, entry_id}]`（只给页面上显示出来的条目的连线）；`flows: [{source: <来源组 ID>, type: <条目类型>, count}]` 是全部出处按「来源组 × 条目类型」的计数，聚合束线的粗细按它画 |
| `GET …/versions/{ver}/lineage/entries/{entry_id}` | 选中条目：`{entry, summary, sources: [出处项], history: [{version, note}]}` |

来源组：

- `kind=kb` 的组是一个知识库，按 `kb_id` 合成一组，`id` 为 `kb:<kb_id>`，带 `kb_id`。资料只登记了知识库名、onto-hub 也没查到这个库时，`kb_id` 为 `null`，组按库名区分（`id` 为 `kb:<库名>`）。
- 组里一份文档只出一项。同一份文档可能登记过几个资料路径（例如示例包用原名，建模把文件名里的空白换成 `_` 后另存一份），`doc_id` 相同的算同一份，项的 `id` 取最先登记的路径。

出处项：

```json
{"anchor": "file:resource/others/一次网运行调度规程.pdf#p:12",
 "quote": "一次网小时失水率超过循环水量的 1% 时……",
 "doc": {"kind": "kb", "kb_id": "…", "doc_id": "…", "title": "一次网运行调度规程（2025 修订）.pdf",
         "kb_name": "换热站运维知识库", "folder": "运行规程/一次网", "page": 12, "locator": "4.2 节"},
 "resolvable": true}
```

- `doc.kind` 取 `kb`（来自知识库）、`upload`（直接上传给建模的资料）、`table`（数据源表）。
- `doc.kb_id`、`doc.doc_id` 可以为 `null`。资料只登记了知识库名、文件夹和标题时（例如示例包），onto-hub 第一次读到它就经 kb-gateway 按库名找库、按标题和文件夹找文档，找到的 ID 写回资料记录；找不到时保持 `null`，过一段时间再找，调用方可按 `kb_name`、`folder`、`title` 自己定位。只找到库时只有 `kb_id`。
  - 标题比较不计全角半角、大小写、空白和下划线（以及建模换成 `_` 的「|，。；、#」），扩展名必须相同；先认完全同名的，再认这样宽松同名的。
  - 同名的多份文档按文件夹区分；资料没记文件夹、或几份都在同一文件夹时分不清，不补。
- `doc.page` 为 `null` 表示锚点里没有页码（按行、按表格单元格定位的看 `locator`）；`locator` 也可以为 `null`。
- `resolvable=false` 表示锚点指向的资料已不在知识库里。
- `POST /v1/packages/{pid}/requests {kind: "add_provenance", entry_id, version}`：请建模给这一条补出处。onto-hub 把它排进这个包的建模工作区，返回 `{request_id, state: queued}`。

## 7. 版本差异

`GET …/versions/{ver}/diff?against=<版本>`（默认对父版本）：`{against, changes: [{op: add\|modify\|remove, type, key, title, summary}], total}`。`summary` 是一句话，例如「阈值 1.5% → 1%」「别名 + 补水装置」，由 onto-hub 比对条目的表格字段和正文得出；比不出具体字段时写「正文修改」。上限 500 条。

## 8. 设置与权限

| 接口 | 说明 |
|---|---|
| `GET/PUT /v1/packages/{pid}/access` | `{owner, members: [{type: user\|group, id, name, role: owner\|builder\|asker, size?}], tenant_read: bool}`；只有 `owner` 和 `onto-admin` 能改 |
| `GET/PUT /v1/packages/{pid}/settings` | `{default_version, eval: {set_id\|null, cases, auto_before_publish: bool}}`；改 `default_version` 不影响已锁定的会话 |
| `GET /v1/packages/{pid}/answer-guide` | 包的回答指引 `{text, updated_at, updated_by, source: manual\|rsi, history: [{at, source, rsi_task_id?}]}`。消费 run 的 `instructions` = 宿主系统提示 + 空行 + 回答指引（≤8000 字，超出时截断旧指引的尾部） |
| `POST /v1/packages/{pid}/answer-guide` | `{instructions, mode: prepend\|replace, rsi_task_id?}`：采纳 RSI 结果时用 `prepend`（新指引放在旧指引前面，和 RSI 评测时的拼法一致）；要求 `owner` |

## 9. 评测与优化

| 接口 | 说明 |
|---|---|
| `GET …/versions/{ver}/evaluations` | 这个版本的评测记录 `[{id, state, score, cases, passed, partial, failed, at}]` |
| `POST …/versions/{ver}/evaluations` | 发起评测 `{set_id?}`，返回 `{id, state: queued}` |
| `GET /v1/evaluations/{eid}/failures` | 失败题 `[{case_id, question, expected, actual, verdict, reason, category: knowledge\|usage\|data}]` |
| `POST /v1/packages/{pid}/optimizations` | 「用 RSI 优化」的准备：`{version, evaluation_id}`。onto-hub 按失败题归因分流：知识类（A 缺失、B 语义模糊）排进建模请求；数据映射类（C）进数据源待处理；题目本身有问题（D）进「题目待修」待处理；运行异常（E）只提示重测；其余作为 RSI 题集。返回 `{routed: {modeling: n, mapping: n}, rsi: {name, target_agent: "kb-consumer", package: {id, version}, dataset: {cases: [{case_id, input, reference: {answer}}]}}}`。插件后端拿 `rsi` 部分在 Swarm 里创建并启动 RSI 任务（RSI 驱动三方智能体见设计文档 D13） |

RSI 任务的记录：`POST /v1/packages/{pid}/optimizations/{oid}/rsi-task {task_id}`（插件后端在 Swarm 里建好任务后登记）；`GET /v1/packages/{pid}/optimizations?version=` 列出优化记录 `[{id, version, routed, rsi: {task_id, state?, best_score?, adopted}}]`，概览「评测与优化」卡显示最近一条。RSI 任务的状态由插件后端从 Swarm 读，onto-hub 只存编号和是否已采纳。

## 9.1 Hub 兼容的取包接口

评测服务只会从知识包 Hub 取包（按 `{ontology_id, release_id, package_digest}`）。onto-hub 提供 Hub 的四个只读接口，评测服务的 Hub 地址指向 onto-hub，就能直接评测 onto-hub 里的任何版本（含映射修订版）：

| 接口 | 映射 |
|---|---|
| `GET /hub-compat/api/packages` | 调用者能看的包，`ontology_id` = 包 ID |
| `GET /hub-compat/api/packages/{ontology_id}/releases` | 版本列表，`release_id` = 版本号 |
| `GET /hub-compat/api/packages/{ontology_id}/releases/{release_id}` | 版本回执，`package_digest` = 版本摘要 |
| `GET /hub-compat/api/packages/{ontology_id}/releases/{release_id}/package` | 版本包文件（映射文件按 §3.2 生成），响应头 `X-Package-Digest` |

`release_id` 只允许 `[A-Za-z0-9_-]`，所以版本号里的点换成连字符（`1.3.0` → `1-3-0`）。评测服务要求包文件顶层目录、manifest 的 `id`、`ontology_id` 三者一致，所以这里给出的包文件把顶层目录和 manifest `id` 改成包 ID，其余文件逐字节不变。

鉴权照 Hub：`X-Hub-Service-Token`（onto-hub 部署配置里的评测服务令牌）加用户的 auth-server 令牌（onto-hub 按 auth-server 的公钥验签，用户名去掉联邦前缀 `kbs.<租户>.` 后对回 kb-suite 用户判权限）。

## 10. 事件

`GET /v1/events?package=<pid>`（SSE）：`package.updated`、`version.created`、`building.progress`、`mapping.updated`、`evaluation.updated`。帧 `id: <seq>` 可续读，缓冲 30 分钟。

## 11. 兼容

- 字段只增不改；改变含义出 v2，两版并行至少一个发布周期。
- 调用方忽略不认识的字段。
