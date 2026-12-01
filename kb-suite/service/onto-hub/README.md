# onto-hub

kb-suite 的本体包服务。本体包在 kb-suite 里以它为准：建模发布的包、映射修订出的版本都登记在这里，成为不可变的版本。本体包页和两个三方智能体都从这里读包。

服务分两部分：

| 部分 | 代码 | 契约 |
|---|---|---|
| 包登记表：包、版本、包文件、概览、图谱、文件、血缘、差异、权限、事件 | `onto_hub/registry/` | `contracts/ontology-package/v1` |
| 运行编排：建模和消费的 run、卡片、证据 | `onto_hub/runs/` 等 | `contracts/ontology-agent/v1` |
| 评测：题集、发起评测、结果快照、失败题、优化分流 | `onto_hub/evaluation/` | `ontology-package/v1` §9 |
| Hub 兼容取包接口（评测服务从这里取包） | `onto_hub/hubcompat/` | `ontology-package/v1` §9.1 |

## 本地运行与测试

```bash
cd kb-suite/service/onto-hub
pip install -e ../onto-kit -e '.[dev]'
python -m pytest -q
ONTOHUB_STATE_DIR=/tmp/onto-hub ONTOHUB_KEYS='plugin=ONTOHUB_PLUGIN_KEY:read,write,manage' \
  ONTOHUB_PLUGIN_KEY=<随机串> ONTOHUB_SEED_DIR=../../deploy/compose/onto/demo/package \
  uvicorn onto_hub.main:app --port 8090
```

`ONTOHUB_SEED_DIR` 指向示例包目录时，空库启动会登记合成的「换热站运维本体」v1.2.0、v1.3.0 和它们的出处资料。出处资料只有知识库名、文件夹和标题，知识库和文档 ID 在第一次读到时经 kb-gateway 补上并写回（示例知识库要先导入，见部署的 `seed-onto`）。示例包的源文件在 `kb-suite/deploy/compose/onto/demo/package/`，`python build.py` 打出 zip。

## 存储

- `<ONTOHUB_STATE_DIR>/onto-hub.db`：SQLite（包、版本、资料对照、会话与提问记录、请求）。
- `<ONTOHUB_STATE_DIR>/evaluation.sqlite3`：评测部分（题集、每人在评测服务里的题集和数据源副本、评测记录与结果快照、评测待处理）。
- `<ONTOHUB_STATE_DIR>/packages/<pid>/<ver>.zip`：版本的包文件，先写临时文件再改名。登记时把 `mappings/object-data-mappings.json` 换成 onto-hub 生成的（对象 → 数据网关资源，见契约 §3.2），把 `manifest.yaml` 的 `version` 改成登记的版本号，其余文件逐字节保留。
- 派生索引（条目、关系、图谱、血缘、差异）按需从包文件解析，进程内缓存最近 16 个版本。

## 配置

环境变量前缀 `ONTOHUB_`：

| 变量 | 默认 | 说明 |
|---|---|---|
| `KEYS` | 空 | 服务密钥：`plugin=ONTOHUB_PLUGIN_KEY:read,write,manage;agent=ONTOHUB_AGENT_KEY:read,write;data=<变量名>:read,manage`，值从所列的环境变量读 |
| `TRUST_MODE` | `off` | 委托令牌：`off`（用 `X-User-Id`，缺省 `local`，`local` 视为 `onto-admin`）、`optional`、`required` |
| `TRUST_JWKS_URL`、`TRUST_ISSUER`、`TRUST_AUDIENCE` | 空、`swarm`、`onto-hub` | 校验委托令牌 |
| `TRUST_REQUIRED_KEYS` | `plugin,agent` | `required` 时必须带令牌的密钥 |
| `SWARM_TOKEN_URL` | 空 | 长任务续期委托令牌（运行编排用） |
| `STATE_DIR` | `/data` | 数据目录 |
| `PUBLIC_URL` | 空 | 适配服务取包文件用的 onto-hub 地址 |
| `DATA_URL`、`DATA_KEY` | 空 | onto-data：映射计数、连接器、对象映射，删包后请它删掉这个包的映射（密钥要带 `manage`）。不配或不可用时概览里映射为 `null`，页面照常，删包照删 |
| `KBGW_URL`、`KBGW_KEY` | 空 | kb-gateway：出处文档的标题、目录、知识库名，以及文档是否还在；出处只登记了名字时按库名、标题和文件夹补知识库和文档 ID（每个库最多读 5000 篇文档，没补全的包 5 分钟后再试） |
| `MODELING_URL`/`MODELING_KEY`、`CONSUMER_URL`/`CONSUMER_KEY` | 空 | 两个适配服务（运行编排用） |
| `UPSTREAM_TIMEOUT_S` | `10` | 调上游的超时 |
| `MAX_PACKAGE_MB` | `64` | 包文件上限 |
| `EVENT_BUFFER_S` | `1800` | `GET /v1/events` 可续读的时长 |
| `SEED_DIR` | 空 | 空库时从这里登记示例包 |
| `HUBCOMPAT_SERVICE_TOKEN` | 空 | Hub 兼容接口要求的 `X-Hub-Service-Token`，即评测服务的 `EVAL_HUB_SERVICE_TOKEN`；不配时接口回 503 |
| `KS_AUTH_JWKS_URL`、`KS_AUTH_ISSUER`、`KS_AUTH_AUDIENCE` | 空、空、`knowledge-scaffold` | 校验评测服务转来的 auth-server 用户令牌（RS256） |
| `KS_AUTH_USER_PREFIX` | `kbs.` | 联邦用户名前缀：`kbs.<租户>.<用户>` 对回 kb-suite 用户 |
| `EVAL_URL` | 空 | 评测服务地址（它的接口在 `/evaluation/api` 下）；不配时发起评测回 503，并说明缺哪些配置 |
| `EVAL_AUTH_TOKEN_URL`、`EVAL_AUTH_CLIENT_SECRET` | 空 | auth-server 的 `/token` 和客户端 `onto-hub` 的密钥（`EVAL_AUTH_CLIENT_ID`、`EVAL_AUTH_AUDIENCE` 可改默认值） |
| `EVAL_GATEWAY_URL` | 同 `DATA_GATEWAY_URL` | 消费引擎访问数据网关的地址；网关密钥本身要在 onto-hub 的环境里（变量名同 `DATA_GATEWAY_TOKEN_ENV`），评测服务把它随数据源交给消费引擎 |
| `EVAL_CONCURRENCY`、`EVAL_POLL_S`、`EVAL_RENEW_BELOW_S`、`EVAL_SUGGESTIONS_WAIT_S` | `4`、`15`、`600`、`2700` | 每轮并发题数、轮询间隔、令牌剩多少秒时重新交换并补给评测服务、等失败归因的上限（其余见 `onto_hub/evaluation/config.py`） |

## 权限

实际能力 = 密钥能力 ∩ 令牌 scope（`onto:read`/`onto:write`/`onto:manage`）∩ 用户在包上的角色。角色：`asker` 可读、`builder` 可构建、`owner` 可管理；租户角色 `onto-admin` 是本租户所有包的 owner。看不到的包一律回 404。不带用户的调用（`optional`/`required` 下不在必带令牌名单里的密钥）代表服务自己，只受密钥能力限制。

## 部署要点

- 镜像：`docker build --build-context onto-kit=kb-suite/service/onto-kit kb-suite/service/onto-hub`。非 root 用户（uid 10001），监听 8080，`/data` 挂卷。
- 健康检查：`GET /healthz`（不要求密钥）。
- 密钥：`ONTOHUB_KEYS` 里每把密钥的值放在单独的环境变量里，由部署生成，不进仓库。onto-data 登记映射修订要调 `POST /v1/packages/{pid}/versions`，它的密钥要带 `manage`。
- 可信层：`ONTOHUB_TRUST_MODE=required`，`ONTOHUB_TRUST_JWKS_URL` 指向 Swarm 的 JWKS（部署网络内地址），`aud` 为 `onto-hub`。
- 依赖：onto-data 和 kb-gateway 都是可选的，缺了只少相应的字段；onto-hub 本身只需要 `/data` 卷。
- 演示：把示例包目录只读挂进容器（例如 `/seed`），设 `ONTOHUB_SEED_DIR=/seed`。
- 包文件下载 `GET /v1/packages/{pid}/versions/{ver}/package.zip` 带 `X-Package-Digest`；适配服务用 `ONTOHUB_PUBLIC_URL` 拼出地址取包。
- 评测：评测服务的 `EVAL_HUB_URL` 指 `http://<onto-hub>/hub-compat`，`EVAL_HUB_SERVICE_TOKEN` 和 `ONTOHUB_HUBCOMPAT_SERVICE_TOKEN` 是同一个值；评测服务、onto-hub、建模、消费共用一个 auth-server，auth-server 的联邦配置里加客户端 `onto-hub`（允许签发方 `swarm`）。评测服务要带 api_gateway 数据源（`feat/eval-service-api-gateway-source`）。消费适配服务要实现 `POST /v1/evaluation-workspaces`。
- 评测的令牌只在内存里：onto-hub 重启后，进行中的评测在发起人下次查看评测列表时接着跑。
