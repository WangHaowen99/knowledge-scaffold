# onto-data

kb-suite 的数据服务，实现契约 `kb-suite/contracts/ontology-data/v1`：

- **连接器**：PostgreSQL、MySQL、SQL Server（SQLAlchemy）、Neo4j（官方驱动）。密码 AES-256-GCM 加密存放，只写不读。测试连接查可达、登录、只读（账号能写就不通过）、读结构。另有读结构、样例（敏感列遮蔽）和「AI 填表」。
- **映射**：对象 → 表（一张主表，其余按关联键连过来）、属性 → 字段、关系 → 关联键，图库是对象 → 节点标签、关系 → 边类型。版本规则是「补空不改版，改动出修订版」（`onto_data/mapping/model.py`）。
- **AI 自动配置**：后台任务，事件流依次是 `read_schema → map_objects → map_attributes → find_joins → test`。映射引擎在 `onto_data/mapping/engine.py`，「拿不准」的阈值都写在 `onto_data/mapping/rules.py`。
- **试查**：按映射用 sqlglot 语法树生成 SQL（Neo4j 生成带参数的 Cypher），检查扇出、空结果、类型，每个对象给一句结论（「3 个补水泵对出 9 行，每个重复 3 次」）。不给样本时自己挑：多数对象连到的那个对象（换热站）里数据最多的一个，加上时间序列里最新的一小时。
- **数据源页用到的字段**：映射里的 `suggestions`（建议绑定或已绑定的连接器）、对象的 `notes`（「AI 怎么配的」）、关联键的 `label`（键的业务名），没配的对象也列出（`tables` 为空）。
- **数据网关**：消费端 `api_gateway` 1.0 的 `v1/health`、`v1/catalog`、`v1/query`。每个对象一个资源、一个操作 `query`，唯一的参数 `q` 是查询原文，由 onto-data 解析成条件（`onto_data/query/understand.py`）。
- **查询日志**：试查和网关查询都记语句、条件、返回行（每格截到 200 字，最多 50 行），保留 30 天。

## 目录

| 路径 | 内容 |
|---|---|
| `onto_data/connectors/` | 连接器类型与表单字段（`kinds.py`）、关系库（`sql.py`）、Neo4j（`graph.py`）、敏感列（`sensitive.py`）、记录与并发（`service.py`） |
| `onto_data/mapping/` | 映射集与版本规则（`model.py`、`service.py`）、引擎（`engine.py`、`similarity.py`、`rules.py`）、关联键实测（`joins.py`）、自动配置任务（`auto.py`） |
| `onto_data/query/` | 语句生成（`build.py`）、执行与日志（`run.py`）、试查（`trial.py`）、查询原文解析（`understand.py`） |
| `onto_data/gateway.py` | 数据网关 |
| `onto_data/hub.py` | onto-hub 客户端（查包角色、取对象定义、登记修订版），以用户身份调用前到 Swarm 换 `aud=onto-hub` 的令牌 |
| `onto_data/autofill.py`、`onto_data/llm.py` | AI 填表；OpenAI 兼容模型的类型化调用 |
| `onto_data/vendor/dataswarm/` | 从 DataSwarm 拷来的只读护栏、库范围校验、方言表（Apache-2.0，见 `kb-suite/NOTICE`） |

## 本地运行与测试

```bash
cd kb-suite/service/onto-data
python3 -m venv /tmp/onto-data-venv
/tmp/onto-data-venv/bin/pip install -e ../onto-kit -e '.[dev]'

# 单测（SQLite 内存库 + 模拟的 onto-hub、Swarm、模型）
/tmp/onto-data-venv/bin/python -m pytest -q

# 集成测试：Docker 起 PostgreSQL 16（导入 deploy/compose/onto/demo/db/postgres.sql）、Neo4j 5，跑完删容器
/tmp/onto-data-venv/bin/python -m pytest -q -m pg
/tmp/onto-data-venv/bin/python -m pytest -q -m neo4j
```

集成测试用本机已有的 `postgres:16`、`neo4j:5-community` 镜像，口令在运行时生成。

镜像：

```bash
docker build --build-context onto-kit=kb-suite/service/onto-kit -t onto-data kb-suite/service/onto-data
```

## 部署要点

**端口**：8080（HTTP，uvicorn）。

**卷**：`/data`，放 SQLite 文件 `onto-data.db`（连接器、映射集、草稿、查询日志）。连接器密码在库里是密文，解密要 `ONTODATA_SECRET_KEY`；主密钥丢了，已存的密码都要重填。

**环境变量**：

| 变量 | 说明 |
|---|---|
| `ONTODATA_KEYS` | 服务密钥，`plugin=ONTODATA_PLUGIN_KEY:read,manage;hub=ONTODATA_HUB_KEY:read,manage;gateway=ONTODATA_GATEWAY_KEY:query`；后面的变量名各自放密钥值 |
| `ONTODATA_PLUGIN_KEY`、`ONTODATA_HUB_KEY`、`ONTODATA_GATEWAY_KEY` | 插件后端、onto-hub、消费引擎（包的数据源配置里的 token）调 onto-data 时出示的密钥 |
| `ONTODATA_SECRET_KEY` | 32 字节主密钥，base64 或 hex，例如 `openssl rand -base64 32` 生成 |
| `ONTODATA_TRUST_MODE` | `off`（默认）\| `optional` \| `required`，含义同 kb-gateway；非 `off` 时要 `ONTODATA_TRUST_JWKS_URL`（Swarm 的 JWKS），`ONTODATA_TRUST_AUDIENCE` 默认 `onto-data` |
| `ONTODATA_TRUST_REQUIRED_KEYS` | `required` 时必须带令牌的密钥名，默认 `plugin` |
| `ONTODATA_HUB_URL` | onto-hub 地址 |
| `ONTOHUB_DATA_KEY` | onto-data 调 onto-hub 时出示的密钥（onto-hub 那边要给它 `read,manage`，登记修订版要 manage） |
| `ONTODATA_SWARM_TOKEN_URL` | Swarm 的 `POST /trust/v1/token`。以用户身份调 onto-hub 前，用收到的委托令牌换一张 `aud=onto-hub` 的令牌（scope 取原令牌里 `onto:*` 的部分，没有就 `onto:read`），按有效期缓存。可信层关闭时不用 |
| `ONTODATA_LLM_BASE_URL`、`ONTODATA_LLM_MODEL`、`ONTODATA_LLM_API_KEY` | OpenAI 兼容模型，可选。用于 AI 填表、自动配置的复核、规则解析不出的查询原文；不配时全部走规则，结果里写明 |
| `ONTODATA_LLM_TIMEOUT_S`（60）、`ONTODATA_LLM_QUERY_TIMEOUT_S`（12）、`ONTODATA_LLM_REVIEW_TIMEOUT_S`（40） | 单次模型调用的上限；查询里解析原文的模型调用（含重试）的总时长，要留在消费端一次查数约 30 秒之内；自动配置里每个复核（字段、每个图连接器）的总时长，几个复核同时跑。超时就用规则结果，自动配置的进度里记一行 |
| `ONTODATA_EGRESS_DENY` | 拒绝连接的网段，逗号分隔，填部署网络的网段（例如 compose 网络）。回环、链路本地、组播、未指定地址始终拒绝 |
| `ONTODATA_EGRESS_ALLOW` | 例外放行的主机名或网段，例如部署网络里的演示库 `demo-db` |
| `ONTODATA_STATEMENT_TIMEOUT_S`、`ONTODATA_CONNECT_TIMEOUT_S`、`ONTODATA_MAX_ROWS`、`ONTODATA_CONNECTOR_CONCURRENCY`、`ONTODATA_QUERY_LOG_DAYS` | 默认 15、5、1000、4、30，对应契约 §7、§8 |
| `ONTODATA_TENANT` | 租户，默认 `default` |

**出口网络**：onto-data 要能连到业务库（关系库端口、Neo4j 的 bolt 端口），这是它和 onto-hub 分成两个进程的原因；只连连接器里登记的主机和端口，主机名解析一次并按解析出的地址连接。部署网络内的服务地址用 `ONTODATA_EGRESS_DENY` 挡住；演示库在部署网络里时用 `ONTODATA_EGRESS_ALLOW` 放行它的主机名。

**只读账号**：PostgreSQL、MySQL、SQL Server 要给只读账号（测试连接时账号能写就不通过）；会话还会设成只读（PostgreSQL `default_transaction_read_only`、MySQL `SET SESSION TRANSACTION READ ONLY`），每条语句都过只读护栏。Neo4j 社区版没有角色，测试连接会注明，onto-data 一律用读事务访问（Neo4j 拒绝读事务里的写）。

**演示数据**：`kb-suite/deploy/compose/onto/demo/db/postgres.sql`（12 张表、186 个字段，放进 postgres 镜像的 `/docker-entrypoint-initdb.d/`，要设 `DEMO_DB_READER_PASSWORD`，会建只读账号 `reader`）和 `neo4j.cypher`（`cypher-shell -f` 导入）。全部是合成数据。

## 几个实现上的决定

- **包删了，映射跟着删**。onto-hub 删包后调 `DELETE /v1/packages/{pid}/mapping`。只有 onto-hub 说没有这个包（不带用户查，回 404 且错误码 `not_found`）才删：映射集、草稿、记下的包名、角色缓存，并停掉这个包的自动配置任务。删包时 onto-hub 没连上 onto-data 留下的映射，会在删连接器被它挡住时按同样的判断清掉。
- **映射集按包版本存**。一个版本没有映射集时，沿用父版本的（只留新版本里还有的对象），记一条「沿用 x.y.z 的映射」。修订版的映射集在发布草稿时写入。
- **草稿存的是改动列表**，叠在当前映射集上显示和发布。同一处改两次以后一次为准；改回当前值就从草稿里去掉。
- **补空和确认**直接写当前映射集，`rev` 加一，消费端的目录修订号跟着变。
- **关联键**：只在像标识的列（`*_id`、`*_no`、主键、注释里有「编号」）之间找候选，按命名、注释、类型配对，再实测「一」那一侧是否唯一、「多」那一侧的取值有多少能在「一」那一侧找到（取「多」侧不同的键最多 1000 个，用 `EXISTS` 在「一」侧整表里查）。规则见 `rules.py`。
- **模型只能加候选、把结论降为待确认**，不能让任何一项变成 `auto`；模型的输出不在已有表、字段、取值里的一律丢掉。
- **查询原文解析**：先在映射列的取值字典里找标识值（本对象的标识和名称、经关系连到的对象的标识和名称、取值少的文字属性），再用正则读日期和聚合词；还剩字母数字认不出时才问一次模型。
