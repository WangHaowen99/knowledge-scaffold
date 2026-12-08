# consumer-adapter

实现契约 `contracts/consumer-agent/v1`，对接 agent-solution 消费端（`common/knowledge-scaffold/consumer`，`origin/main`）的 `/agentic/*`。onto-hub 只认契约，不认识消费端。

## 做什么

| 契约 | 消费端上的做法 |
|---|---|
| `PUT /v1/packages/{pid}/versions/{ver}` | 从 onto-hub 下载 zip（核对 digest，按 digest 缓存在 `/data/packages`），导入调用者在这个版本上的工作空间（`POST /agentic/ontologies/import-zip`），把数据源配成 `api_gateway`（`PUT …/data-source` + `POST …/data-source/test`）。同一 digest 重复调用不再下载、不再导入；同一版本来了新 digest（映射补空）就覆盖导入 |
| `POST /v1/sessions` | 建消费端会话并带 `selected_ontology_id`；工作空间里只有这一个版本，锁定的就是它，返回前核对 `metadata.selected_ontology_version`。不带包的会话建在这个用户的无本体包工作空间里，不带 `selected_ontology_id` |
| `POST /v1/evaluation-workspaces` | 以调用者身份建一个评测专用工作空间（`kbs-eval-…`，名字带 `eval`），一人一包一个，不共享、不建会话、本服务不往里导包也不配数据源（评测服务自己做）。重复调用返回同一个；消费端里没了就按原编号重建 |
| `POST /v1/sessions/{sid}/runs` | `POST /agentic/runs`（带 `Idempotency-Key` 和 `arguments.selected_ontology_id/_version`），订阅 SSE 并归一成契约事件 |
| `POST /v1/runs/{rid}/interactions/{iid}` | 消费端要求新开 run：带 `interaction_response` 再 `POST /agentic/runs`，事件续在同一个 `rid` 上 |
| `POST /v1/runs/{rid}/cancel` | 运行中：`POST /agentic/runs/{id}/cancel`；等回答时：`POST /agentic/sessions/{sid}/interactions/{iid}/cancel` |
| `GET /v1/runs/{rid}/tool-outputs/{call_id}` | `GET /agentic/sessions/{sid}/runs/{rid}/tool-outputs/{output_ref}`（≤10 MB） |
| `GET /v1/evidence/{id}` | `GET /agentic/evidence/{id}`，在调用者自己的工作空间里找 |
| `GET /v1/runtime`、`PUT /v1/runtime/model` | 沙箱按部署声明；脚本超时和模型读 `GET /api/system-config`；改模型用 `PATCH /api/system-config`（`llm` 节） |

### 事件归一

| 消费端 | 契约 |
|---|---|
| `tool.started` 的 `name` | `kind`：`ontology_context`→`read_ontology`，`ontology_evidence_search`→`search_evidence`，`business_data_search`→`query_data`，`execute_script`→`run_script`，其余 `other` |
| `input_preview` | `target`：`read_ontology` 取 `resource/key`（`root` 的 key 为空，`asset` 无 target）；`query_data` 是 `{object, entity}`；`run_script` 是 `{operation, operation_key}`。`input` 去掉 `ontology_id`；`run_script` 的 `input` 是 `{operation_key, arguments}`。`seq` 是这次 run 里的第几个工具调用 |
| `tool.finished` | `status`：completed→ok、failed→error、cancelled→cancelled。`output_preview` 被截断（4096 字）且有 `output_ref` 时，`query_data`、`search_evidence`、`run_script` 先取全文再解析。`query_data`：`rows`（≤50）、`row_count`、`columns`、`request_ids`；`search_evidence`：`hits`；`run_script`：`stdout`（≤8000 字）和 `tool.result.authoritative` 的 `result`。`truncated` 表示事件里有删减，全文用 tool-outputs 取 |
| `tool.progress` | `{call_id, message}` |
| `token.delta` | `answer.delta` |
| `interaction.requested` + `turn.finished(awaiting_input)` | `interaction` + `finished{state: awaiting_input}`；事件流不关，回答后的事件接着发 |
| `turn.finished` | `finished{state, content, usage?, error?}` |

断线用 `after_seq` 续读（最多重连 5 次）；410 时读 `GET /agentic/sessions/{id}` 里持久化的事件补齐；那里也没有结束事件，说明消费端把这次运行丢了（重启），回 `finished{state: failed, error.code: engine_run_interrupted}`。

### `request_ids` 从哪来：数据网关中转

消费端的 `api_gateway` 每次查询自己生成 `request_id` 发给网关，但它的公开事件里没有这个编号（`api_gateway_search.py` 只发计划的资源和操作）。所以默认（`CONSUMER_ADAPTER_GATEWAY_MODE=relay`）数据源的 `url` 指向本服务的 `/relay/<binding>/`：
- 每个工作空间一个 binding 和一个只有它知道的密钥（存在消费端加密的数据源配置里，本服务只存哈希）；
- 中转核对密钥和 `profile`，记下 `request_id`、资源、操作，原样转给 onto-data，带上真正的网关令牌（`ONTODATA_GATEWAY_KEY`，不进消费端）；
- `business_data_search` 结束时，按它的「Provider计划」进度事件认领本次 run 开始后的记录，这就是 `output.request_ids`，和 onto-data 查询日志里的 `request_id` 一一对应。

同一用户同一版本的两个会话同时查同一个资源时，两边的编号可能互换（先来先得）；数据都是这个用户的，不会串到别人。`direct` 模式把 onto-data 地址和令牌直接交给消费端，此时 `request_ids` 为空。

### 为什么一个版本一个工作空间

消费端的数据源按「工作空间 + 本体包」存，同一个包的各版本共用一个；onto-data 却是一个版本一个档案（`<pid>@<ver>`）。同一用户开着两个版本的会话就会抢同一个数据源。所以工作空间按「用户 + 包 + 版本」分：包原样导入，会话锁定唯一的版本，档案各配各的。

代价：
- 每个用户每个版本导入一次；
- 消费端每人最多拥有 `WORKSPACE_MAX_COUNT`（默认 50）个工作空间，到上限时回 409 并提示调大；
- 消费端每人每个工作空间最多 `SESSION_MAX_PER_USER_WORKSPACE`（默认 100）个会话，再建会删最旧的。本服务数到 `CONSUMER_ADAPTER_SESSIONS_PER_WORKSPACE`（默认 100）就为这个版本开下一个工作空间，旧会话不动，回复里带 `notice`。

## 身份

`CONSUMER_ADAPTER_IDENTITY`：

- `exchange`（默认，生产用）：onto-hub 带来 `aud=onto-hub` 的委托令牌。本服务先校验它（`CONSUMER_ADAPTER_JWKS_URL`），再调 Swarm `POST /trust/v1/token`（`audience: ks-auth`、`scope: ks:act`、`actor: agent:kb-consumer`）换出发给 auth-server 的委托令牌，然后用 RFC 8693 令牌交换（`onto_kit.exchange.TokenExchanger`，客户端 `consumer-adapter`）换出这个联邦用户的 auth-server 令牌去调消费端。两段令牌都按用户缓存到快过期；消费端回 401 时丢掉缓存重换一次。
  - 委托令牌的 scope 里要有 `ks:act`，否则 Swarm 拒绝换发（交换只能缩小 scope）。
  - Swarm 换发时保留原令牌的 actor，请求里的 `actor` 只用于审计。
  - 消费端每个请求都回查 auth-server 的 `/userinfo`，并且只认 `admin`、`user` 两种角色；联邦用户必须是 `user`，不能给 `ops`，否则消费端回 503。
- `static`（只用于开发）：用 `CONSUMER_ADAPTER_SERVICE_USERNAME/_PASSWORD` 调 `POST /auth/login`，所有 kb-suite 用户都以这一个账号调消费端。消费端审计里看不到真人，工作空间上限也是所有人共用；本服务仍按 kb-suite 用户分开工作空间和会话。可以配合 `CONSUMER_ADAPTER_TRUST_MODE=off`（用户取 `X-User-Id`）。

改模型要消费端的 `admin`：配 `CONSUMER_ADAPTER_SERVICE_*` 为一个管理员账号；没配时 `PUT /v1/runtime/model` 回 501。读运行环境优先用这个账号，没有就用调用者自己的身份。

## 鉴权

服务密钥 + 委托令牌，用 `onto_kit.caller.Access`：`CONSUMER_ADAPTER_KEYS="hub=CONSUMER_ADAPTER_HUB_KEY:read,write,manage"`（值在环境变量里，和 onto-hub 外发给本服务的密钥同名）。`read`：能力、健康、事件、工具输出、证据、运行环境；`write`：包、会话、评测工作空间、run、回答、取消；`manage`：改模型。`CONSUMER_ADAPTER_TRUST_MODE=required`（默认）时没有委托令牌回 401。会话和 run 只有创建它的用户能看到。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `CONSUMER_ADAPTER_ENGINE_URL` | 必填 | 消费端 backend，如 `http://consumer-backend:5055` |
| `CONSUMER_ADAPTER_KEYS` | 必填 | 见上 |
| `CONSUMER_ADAPTER_TRUST_MODE` | `required` | `off`/`optional`/`required` |
| `CONSUMER_ADAPTER_JWKS_URL` | — | Swarm 的 `/.well-known/jwks.json`；`TRUST_ISSUER` 默认 `swarm`，`TRUST_AUDIENCE` 默认 `onto-hub` |
| `CONSUMER_ADAPTER_IDENTITY` | `exchange` | `exchange`/`static` |
| `CONSUMER_ADAPTER_SWARM_TOKEN_URL` | — | Swarm `POST /trust/v1/token`（部署网络内）；`_SWARM_AUDIENCE` `ks-auth`、`_SWARM_SCOPE` `ks:act`、`_SWARM_ACTOR` `agent:kb-consumer` |
| `CONSUMER_ADAPTER_AUTH_TOKEN_URL` | — | auth-server `POST /token`；`_AUTH_CLIENT_ID` `consumer-adapter`、`_AUTH_CLIENT_SECRET`、`_AUTH_AUDIENCE` `knowledge-scaffold` |
| `CONSUMER_ADAPTER_SERVICE_USERNAME` / `_PASSWORD` | — | 消费端账号：`static` 模式全部调用；两种模式下读写系统模型设置 |
| `CONSUMER_ADAPTER_GATEWAY_MODE` | `relay` | `relay`/`direct` |
| `CONSUMER_ADAPTER_RELAY_URL` | relay 时必填 | 消费端访问本服务的地址，如 `http://consumer-adapter:8080/` |
| `ONTODATA_GATEWAY_KEY` | — | onto-data 数据网关的令牌（onto-hub 默认就在 `token_env` 里写这个名字；没写时也用它）。`token_env` 只能是 `CONSUMER_ADAPTER_GATEWAY_TOKEN_ENVS` 列出的名字，默认 `ONTODATA_GATEWAY_KEY,CONSUMER_ADAPTER_GATEWAY_TOKEN` |
| `CONSUMER_ADAPTER_GATEWAY_TIMEOUT_S` / `_GATEWAY_MAX_ROWS` | `30` / `200` | 写进消费端数据源配置的超时和行数上限 |
| `CONSUMER_ADAPTER_HUB_URL` / `ONTOHUB_CONSUMER_KEY` | — | 本服务到 onto-hub 取包时出示的密钥（命名照「被调方_调用方_KEY」）；只有 `zip_url` 在 `HUB_URL` 下时才带上它和调用者的委托令牌 |
| `CONSUMER_ADAPTER_SANDBOX_MODE` | `local` | `jiuwenbox`/`local`，必须和消费端的 `SANDBOX_EXECUTION_MODE` 一致（`prefer`↔`jiuwenbox`，`legacy`↔`local`） |
| `CONSUMER_ADAPTER_SCRIPT_TIMEOUT_S` | `300` | 读不到消费端系统配置时报的脚本超时 |
| `CONSUMER_ADAPTER_MODEL_BASE_URL_ENVS` | `CONSUMER_ADAPTER_MODEL_BASE_URL` | `PUT /v1/runtime/model` 的 `base_url_env` 只能取这些名字 |
| `CONSUMER_ADAPTER_SESSIONS_PER_WORKSPACE` | `100` | 见上 |
| `CONSUMER_ADAPTER_MAX_PACKAGE_MB` | `64` | — |
| `CONSUMER_ADAPTER_DATA_DIR` | `/data` | SQLite 状态和包缓存 |
| `CONSUMER_ADAPTER_RUN_TTL_S` | `86400` | 结束的 run 在内存里保留多久 |

run 和事件只在内存里：本服务重启后进行中的 run 结束（onto-hub 那边按失败处理），会话、工作空间、包缓存都在 `/data`。

## 部署要点

- 消费栈要起三样：消费端 backend（单 worker、单副本）、auth-server（和建模共用同一个，issuer 字符串四家一致，开令牌交换并登记客户端 `consumer-adapter`）、jiuwenbox 沙箱（特权容器）。
- 建议消费端 `SANDBOX_EXECUTION_MODE=prefer`，本服务 `CONSUMER_ADAPTER_SANDBOX_MODE=jiuwenbox`：脚本在 jiuwenbox 里跑，包只读挂载、网络只放行这次运行的数据代理，计算抽屉里「网络关闭、只读本体包」才是真的。消费端在 jiuwenbox 不可用时会退回本地子进程（`fallback_local`），部署时要确认 jiuwenbox 健康。
- 消费端调本服务的中转（`CONSUMER_ADAPTER_RELAY_URL`），本服务调消费端、onto-data、Swarm 的 `/trust/v1/token`、auth-server、onto-hub：放在同一个部署网络里。消费端用 `requests` 访问数据源，会读 `HTTP_PROXY`；有代理时把本服务的主机名加进消费端的 `NO_PROXY`。
- 消费端的 `WORKSPACE_MAX_COUNT`（每人拥有的工作空间数，默认 50）按「每人会用到的包版本数」调大。
- 委托令牌的 scope 要含 `ks:act`（参与者在 Swarm 里要被授予这个 scope）。
- 构建：`docker build --build-context onto-kit=<kb-suite>/service/onto-kit <kb-suite>/service/consumer-adapter`；镜像以非 root 运行，`/data` 挂卷。

## 测试

```bash
cd kb-suite/service/consumer-adapter
python3 -m venv .venv && .venv/bin/pip install -e ../onto-kit -e '.[dev]'
.venv/bin/python -m pytest -q
```

测试在本机回环端口上起一整套：本服务、按消费端代码行为写的假消费端（`tests/fake_consumer.py`，SSE 帧和 payload 字段照 `agent/runtime/adapter.py`、`agent/tools/events.py`、`api_gateway_search.py`）、假 onto-data 网关、假 Swarm + auth-server + onto-hub（`tests/fake_services.py`）。

对真实部署的契约检查（默认不跑）：`tests/contract/run_against_real.py`，用法见文件开头。
