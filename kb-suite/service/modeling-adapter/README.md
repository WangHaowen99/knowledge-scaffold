# modeling-adapter

把 knowledge-scaffold 的建模服务 onto-modeling（PR 555 插件化版，`/api/v1`）翻译成 kb-suite 的
`contracts/modeling-agent/v1`。onto-hub 只认契约，换建模引擎只换这个服务。

## 做什么

| 契约 | onto-modeling（接口编号见它的 `docs/api-v1.md`，以代码为准） |
|---|---|
| `POST /v1/workspaces` | 新建项目 `P-02`；给了 `base` 时从 onto-hub 取版本 zip，`U-01`（`project_import`）+ `P-11` 导入为已发布包，再 `PATCH` 写目标。一个包一个工作区，再调同一个 `package_id` 返回原来那个 |
| `POST/GET /v1/workspaces/{wid}/materials` | `R-02` 上传；`R-01` + 资料地图 `R-07` 列出。`meta.source` 存在本服务的 SQLite 里，资料路径 → 知识库文档。文件名里的空白、`|，。；、#` 换成 `_`（引擎的出处核验读到这些字符就断开，带它们的资料永远核验不过）；原名留在 `meta.source.title` |
| `POST /v1/workspaces/{wid}/runs` | `guided`：本次构建自己的对话里逐步做，每步先看 `FL-02` 下一步，属于这一步的照做，否则 `FL-05` 开始节点（之前的构建做完的节点用 `S-20` 发它的命令，见下面 `steps`）；`auto`：项目切到 L4，先做资料分析，再 `AB-03/04` 自主构建 |
| `GET …/runs/{rid}/events` | 对话流 `S-13` + 项目流 `P-15` + 快照（`FL-01`、`S-05`、`AB-05`）翻成契约 §6 的事件；可续读（`?after=`、`Last-Event-ID`），事件存在 SQLite 里，重启后照样续 |
| `POST …/runs/{rid}/steer`、`cancel` | `S-07` 插话；取消时先停本服务的驱动（不然对话一停下它就发下一步的命令），再陪伴打断 `S-08`、自主构建在安全点停 `AB-07` |
| `POST /v1/workspaces/{wid}/questions/{qid}/answer` | 对话里的提问 `S-11`；蓝图里的问题（目标问题、登记的决定）`BP-02`；自主构建挂起的问题 `AB-15` |
| `GET …/publish/check` | `PB-01` 门禁 + 条目出处（`ST-03` 每个条目 `ST-06` 有没有 `file:` 出处） |
| `POST …/releases`、`GET …/releases/{ref}/package.zip` | `PB-03`（数据绑定放宽发布，映射由 onto-data 管）、`PB-07`；响应带 `hub_ref` |

步骤和节点：`research`=`core.research`、`objects`=`core.object`、`operations`=`core.operation`、
`rules_metrics`=`core.metric`、`validate`=`core.validate`、`publish`=`core.publish`。

事件怎么来：

- `steps`：节点状态（导入后带「需复核」的算没做完），当前步骤在跑，有问题等人时 `waiting_user`。引擎只在一轮的改动合入时确认节点，一轮什么也没改（增量构建里资料没带来新对象）时节点仍是过期或需复核，`FL-02` 也一直推刷新它；所以这一步自己的命令这一轮正常跑完（`S-15` 执行记录 `state: done`）、一个文件也没存（`saved.files: 0`），而节点的完成判定已满足（`FL-01` `stale` 或带需复核的 `confirmed`）时，这一步在本次构建里算 `done`（记在构建数据里，重启后照旧），接着做下一步；可选步骤（`core.metric`）这样跑完又没有产出时按 `FL-03` 跳过（`skipped`）；必做步骤没有产出则照旧重试，4 次后失败，原因写「这一步跑完了，但没有写出内容」；
  每次构建都把每一步做一遍。工作区复用时，上一次构建做完的节点在引擎里一直是 `confirmed`：加了新资料也不会过期（没有节点的
  `stale_on` 看 `resource/`）。所以构建开始时已经做完的步骤（`done_before`，记在构建数据里）先是 `pending`（发布这一步一直到出发布卡），要等这次构建的
  对话里有这个节点跑完的执行记录（`S-15` `state: done`），再按上面的判定算 `done`；重启后接着跑的构建先看对话里有没有这样的
  记录，不重复发命令。资料分析这时发「追加资料分析」（`/ontology-research 追加`，主命令在已有报告时只核验、不读新资料），
  并点名资料地图（`R-07`）里还没读进报告的资料；每一步的第一条命令带上这次构建的 `instruction`（校验除外：它的参数是条目名）。
  `auto` 只对资料分析这样做，之后重做哪些步骤由自主构建定（它重做过期的节点，不重做已确认的）；
- `materials`：资料地图按 `meta.source.folder` 聚合，`name` 是完整的文件夹路径（onto-hub 再换成相对用户所选文件夹的叫法）；
  被资料分析报告引用或抽出了条目的算「选用」；
- `message`：每一步做完一句话，只用引擎事实拼（数量、新增条目名、和基础版本是否一致）；助手自己的正文不转，
  只有用户 `steer` 之后那一轮的回复转（去掉 `[[链接]]` 等标记），以及一步没能做完时、出发布卡之前在等用户时
  （「要你定」「等你回答」这类）助手最后那段话（它说了还在等什么）。
  不发 `message.delta`：引擎的流式片段带着标记，拼不干净；
- `question` / `question.resolved`：选项去掉「其他，我来说」（改为 `allow_custom`），去掉「（推荐）」标记改成
  `recommended`；出处锚点取 `anchors`、同一题在决定清单里登记的 `sources`、正文里的 `file:resource/…`，资料路径按
  引擎的资料清单整段认（名字里有括号、空格也不截断），条目文件不算出处。引擎那边超时、打断掉的问题记成
  `{by: "policy", withdrawn: true}`；
- 蓝图里没答的问题（`BP-01 questions[]`）：`guided` 在每次发命令前都问——助手登记了决定却没出卡时，引擎只把它放进
  待处理、照旧往下建，这里不问就没人看得到；答案经 `BP-02` 写回，下一条命令照它改。最后一步（校验）跑的时候也会登记，
  所以出发布卡之前再问一次，答完再发一轮校验命令（附上「用户刚答了决定 N」，校验命令自己会落实已答的决定并标记），
  校验完再出发布卡，最多来回 3 次。`auto` 只问目标问题，其余由引擎按策略代答。上一次构建没答完就结束的，下一次构建再问；
- `check`：结构与引用（知识包结构、确定性契约、求解契约门禁合并）、条目出处 `有出处 / 全部`（八成以上算通过）、
  数据绑定（没对上时「还没接数据源，属性对不上数据 · 不挡发布」）、建模阶段和插件关卡各一行；
- `changes`、`ready_to_publish`：本次构建开始时和结束时的条目表比较（`changes` 另带 `added_items: [{type, key, name}]`，
  `modified`、`removed` 每项带 `name`，各最多 500 条，onto-hub 据此在发布卡里列出变更）；`delta` 和上次发布（或导入的基础版本）比；
- `finished`：`completed`（发布步骤停在 `waiting_user`，等 onto-hub 发起发布）；失败时 `failed` 带
  `error: {code, message}`，一步做了 4 次还没完成是 `step_failed`（`message` 带原因，比如「检查报告里还有没处理的问题」），
  发布检查不过是 `check_failed`，自主构建没跑完是 `autobuild_failed`；取消是 `cancelled`。
  问题等人回答时不发 `finished`，只发 `question` 和 `state: waiting_user`，回答后同一个构建接着往下跑。

校验节点要等 `reports/` 下所有检查报告都没有 `[ ]` 条目才算完成（`FL-01 stage` 这时是「校验待审阅」）。校验命令每次
写新报告，不回头处理旧报告里留下的条目，单纯重跑不会收敛；这时本服务照引擎待处理里「发给助手修复」的做法，
在 `/ontology-validate` 后面附上「处理各份检查报告里还没处理的 [ ] 条目」。

引擎在已有对象、操作的项目上加了新资料后会出现「增量更新」节点（`core.update`）。契约的步骤里没有它，
本服务结束这一轮（`FL-03`「这一轮不处理」，只让节点隐藏，不改别的节点状态），按主线把每一步再做一遍（见 `steps`）。

## 身份（契约 §8）

`MODELING_ADAPTER_IDENTITY`：

- `exchange`（生产）：onto-hub 带来的委托令牌（`aud=onto-hub`）先到 Swarm `POST /trust/v1/token` 缩成
  `aud=ks-auth`、只留 `ks:act`，再到 auth-server 做 RFC 8693 令牌交换，拿这个用户的 auth-server 令牌调建模。
  按用户缓存到过期前两分钟；构建在后台跑时，本服务在委托令牌快过期时自己到 Swarm 续（不超过它的 `gnt`）。
  续不了时构建停下（`state: waiting_user, reason: delegation_expired`），已打开的事件流在下一次心跳时断开，onto-hub
  重连（读事件）、回答、插话时带来新令牌，构建就接着跑。
- `static`：**只给开发和测试用，不是生产方式**。一个固定的建模账号登录（`POST /api/v1/auth/login`，过期用
  `/api/v1/auth/refresh`），所有人都以它的身份建模，引擎分不出人，发布到 Hub 的也是这个账号。建模没开登录（本地模式）
  时不带令牌。只在 auth-server 还没有令牌交换时用。

onto-modeling 一个项目只有一个所有者。`exchange` 下工作区归第一次建它的人，别的 builder 调这个工作区时引擎回
`forbidden`。

## 配置（环境变量，前缀 `MODELING_ADAPTER_`）

| 变量 | 说明 |
|---|---|
| `ENGINE_URL` | onto-modeling 地址（必填），如 `http://onto-modeling:8100` |
| `KEYS` | onto-hub 调本服务用的服务密钥：`hub=MODELING_ADAPTER_HUB_KEY:read,write`（冒号前是放密钥值的环境变量名，就是 onto-hub 出示的那把 `MODELING_ADAPTER_HUB_KEY`） |
| `TRUST_MODE` | `off` / `optional` / `required`（默认），同 onto-kit |
| `JWKS_URL`、`TRUST_ISSUER`、`DELEGATION_AUDIENCE` | Swarm 公钥、签发方（默认 `swarm`）、委托令牌的 aud（默认 `onto-hub`） |
| `IDENTITY` | `exchange`（默认）/ `static` |
| `SWARM_TOKEN_URL`、`KS_AUDIENCE`、`SWARM_SCOPE`、`SWARM_ACTOR` | `exchange`：Swarm 换令牌地址；auth-server 在 Swarm 的名字（默认 `ks-auth`）；缩到的 scope（默认 `ks:act`，可信层默认授予 `agent:kb-modeling`、`agent:kb-consumer`、`plugin:kb-onto`）；本服务在日志里的叫法（默认 `agent:kb-modeling`，只作审计说明：请求里的 actor 用收到的令牌里的那个，Swarm 换发时也保留它） |
| `AUTH_TOKEN_URL`、`AUTH_CLIENT_ID`、`AUTH_CLIENT_SECRET`、`AUTH_AUDIENCE` | `exchange`：auth-server 的 `/token`、本服务的客户端（默认 `modeling-adapter`）和密钥、要的 audience（默认 `knowledge-scaffold`） |
| `STATIC_USERNAME`、`STATIC_PASSWORD` | `static` 用的账号 |
| `ONTOHUB_URL` | `base.zip_url` 只能指向这里（和 onto-hub 的 `PUBLIC_URL` 一致） |
| `ONTOHUB_MODELING_KEY`（不带前缀） | 本服务到 onto-hub 取基础版本 zip 时出示的密钥（命名照「被调方_调用方_KEY」）；onto-hub 的 `ONTOHUB_KEYS` 里要有一项用它、带 `read`。取包时同时带用户的委托令牌 |
| `DATA_DIR` | SQLite 所在目录，默认 `/data` |
| `POLL_S`、`ENGINE_TIMEOUT_S` | 快照轮询间隔（默认 5 秒）、单次调用超时（默认 30 秒） |

## 部署要点

- 需要的建模栈服务：
  - **onto-modeling**（PR 555）：必需。`ONTO_WEB_AUTH_URL` 指向下面的 auth-server；
  - **连接器网关**（onto-modeling 镜像的 `connector-gateway` 目标，8120）：实际必需，没有它 PDF、Word、Excel
    一直「等待转换」，建模命令也一直等；
  - **auth-server**：`exchange` 身份和发布都要。需要加上 RFC 8693 令牌交换（`AUTH_FEDERATION_CONFIG`：可信签发方
    Swarm、`audience=ks-auth`、`required_scope=ks:act`、`allowed_actors` 写上 onto-hub 委托令牌里的 actor，客户端
    `modeling-adapter` 和它的密钥）。建模、消费、Hub、评测四家要指向同一个 auth-server、同一个 issuer；
  - **knowledge-hub**：发布必需（建模把包写进 Hub，`hub_ref` 给评测服务取包用）；
  - 模型网关：建模自己要。
- 本服务和 onto-modeling、auth-server、Swarm 的 `/trust/v1/token`、onto-hub 要在同一个部署网络里；auth-server 不对外。
- 一个卷挂 `/data`。构建事件、问题、资料来源都在里面；令牌只在内存，重启后在跑的构建等 onto-hub 带新令牌来续。
- 健康检查：`GET /v1/health`（不要密钥）。
- 镜像：`docker build --build-context onto-kit=<kb-suite>/service/onto-kit <kb-suite>/service/modeling-adapter`，
  容器内 8080，非 root。
- 不提供评测（`capabilities.features` 里没有 `evaluation`，`/v1/evaluations*` 回 501）。

## 开发

```
python3 -m venv /tmp/modeling-adapter-venv
/tmp/modeling-adapter-venv/bin/pip install -e ../onto-kit -e '.[dev]'
/tmp/modeling-adapter-venv/bin/python -m pytest -q
```

测试用 `tests/fake_onto_modeling.py`（照 PR 555 代码行为写的假建模服务，起在本机随机端口），Swarm 和 auth-server
用 `httpx.MockTransport`。

对真实 PR 555 栈跑最短序列（默认跳过）：

```
MODELING_ADAPTER_REAL_URL=http://<onto-modeling>:8100 \
MODELING_ADAPTER_REAL_USERNAME=<账号> MODELING_ADAPTER_REAL_PASSWORD=<口令> \
python tests/contract/run_against_real.py
```

可选 `MODELING_ADAPTER_REAL_MODE=auto`、`MODELING_ADAPTER_REAL_RELEASE=1`（连发布和下载一起跑，要有 auth-server 和 Hub）、
`MODELING_ADAPTER_REAL_MATERIAL=<文件>`。脚本在引擎里留下一个项目，跑完手动删。
