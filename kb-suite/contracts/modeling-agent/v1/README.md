# modeling-agent/v1

onto-hub 对「建模引擎」的要求。任何建模引擎只要经一个适配服务实现本契约，就能接进 kb-suite。参考实现是 `service/modeling-adapter`，它对接 knowledge-scaffold onto-modeling 的 `/api/v1`（PR 555 插件化版）。

onto-hub 只认本契约，不认识具体的建模产品。

## 1. 名词

| 名词 | 意思 |
|---|---|
| 工作区 | 建模引擎里一个包的构建空间。一个本体包对应一个工作区，跨版本复用 |
| 资料 | 交给建模的原始文件。kb-suite 从知识库取原件上传，并带上来源信息 |
| 构建 | 一次「读资料 → 提取 → 校验」的运行 |
| 步骤 | 构建的固定阶段：`research` 资料分析、`objects` 提取对象、`operations` 提取操作、`rules_metrics` 提取规则与指标、`validate` 校验、`publish` 发布 |
| 发布 | 引擎把工作区渲染成一个本体包 zip（ontology-package 0.1/0.2）。版本号由 onto-hub 定，引擎的版本号只作为 `release_ref` 记下 |

## 2. 通用约定

- 传输、错误、时间同 `ontology-package/v1` §2。
- 鉴权：onto-hub 用 `Authorization: Bearer <ONTOHUB_MODELING_KEY>` 调适配服务，并带 `X-Delegation-Token`（`aud=onto-hub` 的那张，适配服务据此换取引擎认可的用户令牌，见 §8）。没有令牌时适配服务回 401 `auth_required`。
- 所有写操作带 `Idempotency-Key`，同键重试返回同一结果。

## 3. 能力

`GET /v1/capabilities`：

```json
{"contract": "modeling-agent/v1",
 "provider": {"type": "onto-modeling", "version": "…", "label": "建模"},
 "features": ["materials.map", "questions", "auto_build", "check", "release.zip", "anchors.file"],
 "limits": {"max_material_mb": 20, "max_materials": 500}}
```

`GET /v1/health`：`{ok, engine: {reachable, version}}`。

## 4. 工作区与资料

| 接口 | 说明 |
|---|---|
| `POST /v1/workspaces` | `{package_id, name, goal?, base?: {version, zip_url}}`；`base` 给出时，引擎从这个包继续构建。返回 `{workspace_id}` |
| `GET /v1/workspaces/{wid}` | `{workspace_id, package_id, name, state: idle\|building\|waiting_user\|error, current_run?, counts}` |
| `POST /v1/workspaces/{wid}/materials` | multipart：`file` + `meta`（JSON：`{source: {kind: kb\|upload, kb_id?, doc_id?, folder?, title}}`）。返回 `{material_id, path}`；`path` 是引擎里的资料路径，出处锚点 `file:<path>#…` 用它 |
| `GET /v1/workspaces/{wid}/materials` | `[{material_id, path, source, state: pending\|converted\|failed, read: none\|partial\|full, used: bool}]` |

onto-hub 自己保存 `path → source` 的对照，用来把出处换算成知识库文档。

## 5. 构建

| 接口 | 说明 |
|---|---|
| `POST /v1/workspaces/{wid}/runs` | `{instruction, mode: "guided"\|"auto"}`。`guided`：引擎遇到拿不准的地方提问；`auto`：引擎按自己的策略代答，只把必须由人决定的问题留下。返回 `{run_id}` |
| `GET /v1/workspaces/{wid}/runs/{rid}/events?after=` | SSE，见 §6 |
| `POST /v1/workspaces/{wid}/runs/{rid}/steer` | `{text}` |
| `POST /v1/workspaces/{wid}/runs/{rid}/cancel` | — |
| `POST /v1/workspaces/{wid}/questions/{qid}/answer` | `{option_id}` 或 `{custom_text}` |

## 6. 构建事件

| type | data |
|---|---|
| `steps` | `{items: [{id, title, state: pending\|running\|waiting_user\|done\|skipped\|failed, result?}]}`，每次变化推整份。每次构建都按这次的 `instruction` 和工作区里现有的资料重做步骤：之前的构建做完的步骤在这次构建开始时是 `pending`，这次构建里引擎做过这一步、认可做完才是 `done`（`guided` 是每一步；`auto` 是资料分析，之后的步骤由引擎按自己的策略决定要不要重做，输入没变、已经做完的可以不重做）。一步做完但没有可改的（增量构建里资料没带来新内容）也是 `done`；可选步骤没有内容是 `skipped` |
| `materials` | `{groups: [{name, used, total}], read_pct, done: bool}`。`groups` 按资料的 `folder` 聚合 |
| `message` | `{text}`：给用户看的一句进展，例如「提取对象：18 个，和 v1.2.0 一致；有一处要你确认。」 |
| `message.delta` | `{text}`：流式片段 |
| `question` | `{question_id, title, background, anchors: ["file:…"], options: [{id, label, recommended: bool}], allow_custom: bool}` |
| `question.resolved` | `{question_id, option_id?, custom_text?, by: user\|policy, withdrawn?: true}`。`withdrawn` 表示没人回答、引擎把问题撤了（不是作答，不带选项）。引擎等太久撤掉的卡如果问的是已登记、还没回答的决定，不发这个事件：卡保持打开，之后的回答写进决定清单，同一个决定不再出第二张卡 |
| `check` | `{passed: bool, items: [{id: structure\|provenance\|mapping\|…, label, status: ok\|warn\|fail, value, blocking: bool}]}` |
| `changes` | `{added: {operations: 3, rules: 3}, added_items: [{type, key, name}], modified: [{type, key, name, summary}], removed: [{type, key, name}]}`；三个列表每类最多 500 条 |
| `ready_to_publish` | `{counts: {objects, operations, rules, metrics, scripts}, delta: {…}}` |
| `state` | `{state}` |
| `finished` | `{state: completed\|failed\|cancelled\|waiting_user, error?}` |

## 7. 发布

| 接口 | 说明 |
|---|---|
| `GET /v1/workspaces/{wid}/publish/check` | 同 `check` 事件的 data |
| `POST /v1/workspaces/{wid}/releases` | `{request_id}`。返回 `{release_ref, digest, created_at, hub_ref?: {ontology_id, release_id, package_digest}}`。`hub_ref` 是引擎把包同时发布到知识包 Hub 时的引用，评测服务按它取包 |
| `GET /v1/workspaces/{wid}/releases/{release_ref}/package.zip` | 包文件 |

发布不改 onto-hub 的登记表；onto-hub 取到 zip 后自己登记新版本。

## 8. 身份

引擎需要什么身份由适配服务负责换取，onto-hub 只给委托令牌。参考实现的做法：用委托令牌向 auth-server 做 RFC 8693 令牌交换（`grant_type=urn:ietf:params:oauth:grant-type:token-exchange`），拿到这个用户的 auth-server 令牌去调 onto-modeling。工作区属于这个用户；同一个包的工作区由包的 `builder` 共同使用，适配服务在引擎侧把他们加为项目成员（引擎支持时）或以包的主人身份运行（引擎只支持单一所有者时，审计里另记实际操作人）。

## 9. 评测

不在本契约里。评测由 onto-hub 直接对接评测服务（设计文档 D14），建模引擎不参与。

## 10. 兼容

字段只增不改；事件类型只增不删，onto-hub 忽略不认识的事件。
