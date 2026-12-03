# consumer-agent/v1

onto-hub 对「消费引擎」的要求。消费引擎加载本体包、回答业务问题；查业务数据一律经 kb-suite 的数据网关（onto-data，见 `ontology-data/v1` §6）。参考实现是 `service/consumer-adapter`，对接 agent-solution `common/knowledge-scaffold/consumer` 的 `/agentic/*`。

## 1. 名词

| 名词 | 意思 |
|---|---|
| 包缓存 | 引擎里存的某个包版本。由 onto-hub 推过去，按 `package_id + version + digest` 唯一 |
| 会话 | 引擎里的对话，创建时锁定一个包版本，之后不变。onto-hub 一个 Swarm 会话对应一个引擎会话 |
| run | 一次提问 |
| 工具调用 | 引擎在 run 里读本体、查数据、跑脚本、检索出处等动作。适配服务把引擎自己的工具名归一成 §5 的 `kind` |

## 2. 通用约定

同 `modeling-agent/v1` §2：服务密钥 `ONTOHUB_CONSUMER_KEY` + 委托令牌；写操作带 `Idempotency-Key`。

## 3. 能力

`GET /v1/capabilities`：`{"contract": "consumer-agent/v1", "provider": {…}, "features": ["interaction", "evidence.lookup", "tool_outputs", "data_gateway"], "limits": {"max_package_mb": 64}}`；`GET /v1/health`。

## 4. 包与会话

| 接口 | 说明 |
|---|---|
| `PUT /v1/packages/{pid}/versions/{ver}` | `{zip_url, digest, data_gateway: {url, profile, token_env}}`。适配服务下载 zip、导入引擎，并把这个包的数据源配成数据网关（profile 一般为 `<pid>@<ver>`）。同一 digest 重复调用直接返回 `{ready: true}` |
| `POST /v1/sessions` | `{package_id?, version?, title?}` → `{session_id}`。适配服务按用户分引擎工作空间（避开引擎每人每工作空间的会话上限）。`package_id`、`version` 要么都给，要么都不给；都不给是不带本体包的会话：放在这个用户的无本体包工作空间里，不导入包、不配数据源，run 不选本体，引擎只按问题和 `context` 作答 |
| `DELETE /v1/sessions/{sid}` | — |
| `POST /v1/evaluation-workspaces` | `{package_id}` → `{workspace_id}`：给当前用户、这个包一个评测专用的引擎工作空间（不共享、不用于会话），评测服务按它跑题。同一用户同一包重复调用返回同一个 |

## 5. run

| 接口 | 说明 |
|---|---|
| `POST /v1/sessions/{sid}/runs` | `{question, context: [{id, text, source}], instructions?: string}`。`instructions` 是回答指引（≤8000 字），适配服务把它放在问题前面交给引擎（引擎有系统提示注入面时优先用注入面）。`context` 是 onto-hub 预先从知识库检索的段落（每条 ≤1500 字，最多 6 条），适配服务把它附在问题后面交给引擎，并要求引用时带 `id`。拼法：`【回答要求】\n<instructions>\n\n【问题】\n<question>`，段落以 `\n\n---\n以下是从知识库检索到的参考资料` 开头；消费端查数据网关时按这条文本规划，onto-data 的目录靠「【问题】」行和段落开头切出问题（`ontology-data/v1` §6.0），改拼法要同时改 onto-data。返回 `{run_id}` |
| `GET /v1/runs/{rid}/events?after=` | SSE，见下 |
| `POST /v1/runs/{rid}/cancel` | — |
| `POST /v1/runs/{rid}/interactions/{iid}` | `{option_id}` 或 `{text}`：回答引擎的追问。适配服务负责续上（引擎要求新开 run 的，由适配服务在内部开，对 onto-hub 仍是同一个 `rid`） |
| `GET /v1/runs/{rid}/tool-outputs/{call_id}` | 某次工具调用的完整输出（引擎截断时用），≤10 MB |

事件：

| type | data |
|---|---|
| `tool.started` | `{call_id, kind, target: {type: root\|object\|operation\|rule\|metric\|script, key}\|null, input, seq}` |
| `tool.progress` | `{call_id, message}` |
| `tool.finished` | `{call_id, status: ok\|error\|cancelled, elapsed_ms, summary, output: {rows?: [..≤50], row_count?, request_ids?: [..], hits?: [{evidence_id, key, resource, section, snippet}], stdout?, result?}, truncated: bool}` |
| `answer.delta` | `{text}` |
| `interaction` | `{interaction_id, prompt, options: [{id, label}]}` |
| `finished` | `{state: completed\|failed\|cancelled\|awaiting_input, content, usage?, error?}` |

`kind` 取值：`read_ontology`（读根目录或条目）、`search_evidence`（包内出处检索）、`query_data`（查业务数据；`output.request_ids` 是它发给数据网关的请求号，onto-hub 用它去数据网关的查询日志取 SQL 和返回行）、`run_script`（跑包里的脚本；`input` 是 `{operation_key, arguments}`）、`other`。

## 6. 证据回查（可选能力 `evidence.lookup`）

`GET /v1/evidence/{evidence_id}`：引擎自己的证据编号（例如包内出处片段）→ `{kind, resource, key, section, content, source_path}`。

## 7. 运行环境（设置页、计算抽屉用）

`GET /v1/runtime`：`{sandbox: {mode: "jiuwenbox"\|"local", network: "off"\|"on", files: "read_only_package"\|"workspace", timeout_s, effective: {mode, network, files, reason?}}, model: {name}}`。`mode` 等是部署配置；`effective` 是本体包脚本实际怎么跑：消费端只对 nl2sql_http、mindsdb 数据源进沙箱，绑数据网关的包退回本地子进程，证据链按 `effective` 写。

`PUT /v1/runtime/model`：`{name, base_url_env?}`，由 onto-hub 下发共用设置。

## 8. 兼容

同 `modeling-agent/v1` §10。
