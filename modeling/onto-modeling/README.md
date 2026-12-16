# Onto Modeling — 本体建模工具 Web 版

基于 Claude Agent SDK 的本体建模 Web 工作台。设计方案见
`/mnt/jianguoyun/meta/design/本体建模工具Web版-方案设计-20260918.md`。

## 确定性执行答案

确定性执行契约必须填写 `answer_field`，指向输出 Schema 中必填的顶层 `string` 字段。
Handler 根据实际计算结果生成完整、非空白的业务答案（包含必要单位和条件），消费侧直接展示该字段，保留完整结构化结果。
答案字段随草稿、保存、发布和导入传递；修改声明会使旧验证失效。沙箱测试应独立确认预期答案与计算值一致。
没有声明答案字段的旧确定性执行包不再接受，需补齐脚本、Schema 和契约并重新验证发布。
跨仓专项测试需要同时检出本次契约对应的消费代码，默认读取同级 `agent-solution/common/knowledge-scaffold/consumer/backend`；其他布局（包括 CI）通过 `CONSUMER_TEST_BACKEND` 指定该目录，不使用本仓保留的旧版 Consumer。
后端测试入口要求 `CONSUMER_TEST_REVISION` 为配套消费提交的完整 SHA，预检目录、版本、工作区及导入依赖。
仅验证跨仓行为用 `bash modeling/onto-modeling/deploy/run-tests.sh cross-repo`；检出、依赖及本地联调规则见 [配套测试说明](deploy/cross-repo-tests.md)。

## 结构

```
onto-modeling/
  backend/    FastAPI 服务：项目/工作区管理、Agent 会话编排（会话池 + SSE）、文件与版本 API
  frontend/   React 19 + Vite 7 + antd + @ant-design/x 三栏工作台
  assets/     官方包：workspace-toolkit 即 core 包（manifest.yaml、flow.yaml），packs/ 下是可选能力包与行业包，
              启动时导入包仓库；packs/<包>/ui/ 是包自带的编辑器，前端构建时一起编译
  deploy/     离线交付包构建、预检与部署脚本
  docs/       架构决策记录（decisions/）、API v1 契约（api-v1.md）、插件化改造的设计与交接文档（plugin-architecture/）
```

插件化改造的现状、分支与接手方式见 [docs/plugin-architecture/handoff.md](docs/plugin-architecture/handoff.md)。

插件开发默认关闭，包括工作台「插件开发」「回到插件开发」入口和插件中心「下载开发 Skill」。如需开放，在部署环境中设置
`ONTO_WEB_PLUGIN_DEV_ENABLED=true`，重启服务并刷新浏览器；源码和离线部署的 compose 都会读取 `.env`。关闭时旧插件对话链接回到正常建模会话，
后端拒绝新建、继续执行插件对话以及修改、安装草稿和下载开发 Skill（403 `feature_disabled`，提示「插件开发暂未开放」）。
历史对话、草稿保留且可通过只读接口读取，已安装插件的使用、安装、启用与升级不受影响。

开放后，开发插件不用读这个仓库：插件中心的分类视图有「下载开发 Skill」，把 zip 放进编码助手，一句需求就能做出能上传的插件包（ADR-0081），静态部分在 `assets/pack-dev-skill/`。

也可以不离开工作台（插件开发模式，ADR-0087）：输入框模式菜单选「插件开发」开一条插件对话，助手只改项目工作区 `plugins/<包名>/` 下的草稿，本体只读；
草稿卡上点「安装并启用到本项目」，平台从主线取草稿、版本号已装过就自动升补丁号，走和「安装插件」上传同一份检查，装到本人名下并启用。

- 插件对话那一轮，助手副本的 `.claude` 指向插件开发装配目录 `<数据目录>/plugin-dev/<哈希>/`（插件助手规则 `assets/plugin-mode/CLAUDE.md`、
  三个分类的开发 Skill、只放行写 `plugins/` 的守卫）；这一轮结束链回建模的装配。
- 接口 `GET|PUT /api/v1/projects/{id}/plugin-drafts…`（契约 F17 PD-01～PD-05）；`plugins/` 不在发布读取范围里，不进知识包。
- 不支持连接器包；守卫只防误改，部署到账号不可信的环境之前要先评估（ADR-0087 Consequences）。

## 启动（开发）

统一认证的密码登录按账号与来源地址累计失败次数，默认在 15 分钟内失败 5 次后冷却 15 分钟。
建模与 Consumer 登录代理保留认证服务的 `429` 和 `Retry-After`，建模登录页按服务端等待时间提示。
配置、代理信任和持久化行为见 [auth-server 配置](../../auth-server/README.md)。

场景本体更新的候选检查通过后，点击完成直接执行服务端完整检查；失败时显示文件及原因并要求重新检查，
读取、检查和完成期间均显示进度。

继承新建时同时上传的资料及用途清单随公共底座、依赖锁和绑定映射写入首个基线版本，
创建重试不追加资料版本。规则分组是独立导入插件，HTTP 新建分组与窄屏布局修复由 0.3.8 包交付。
插件静态检查对直接调用 `crypto.randomUUID()` 的 iframe 脚本提示 HTTP 兼容性风险，提醒作者提供兼容实现。

### 目标冲突与私有包维护

资料分析报告须列出“目标与资料一致性”的来源、结论、依据和目标问题编号。
各报告合计须覆盖实际原资料清单；转换文本按原资料计数，新增资料会使已有验收回执失效。
已识别的目标冲突必须在建模蓝图中由用户回答，不能用报告勾选或删除问题代替确认。
未回答时，后续建模命令、自主构建和发布均受阻；回答变化后需重新核验报告。
该检查核对声明及来源，不代表程序能识别所有业务语义冲突。

“安装插件”页面可清理本人未被引用的私有包，释放名称和安装版本额度。
管理员可在“上传与审核”页面的“管理用户私有包”中查看所有者和版本，确认后独立清理，
无需上传或发布替代包。管理员清理同样校验确认时的 revision，并记录原所有者及操作者。
清理按包名归档全部版本；当前项目、停用条目、归档项目和 Git 历史仍有引用时拒绝清理。
管理员发布自己的同名上传时，可以显式确认接管未被引用的私有名称；
同名同版本也可接管，归档后重新执行完整静态检查，其他检查失败仍不允许发布。
只有当前上传被发布，旧私有版本保留在数据目录的 `packs/.private-archive/`，不进入公开目录。
归档不释放磁盘空间；不提供自动清除历史文件的功能。

生成脚本的过期判断按已有脚本的绑定操作、引用对象、规则、指标、子操作和同目录 Python 依赖计算；
无关操作的变化不会要求重新生成已有脚本。过期入口只刷新受影响的操作。旧确认记录从原确认提交迁移，
不能读取原提交或超出依赖扫描上限时保留保守刷新。只有显式执行且与本轮输入、源码一致的运行验证回执才能确认无改动刷新。

场景模拟默认仅写场景、示例数据、索引与报告，切换命令后不继续上一轮校验修复。宿主写入范围及场景变更集合入均检查范围。
推演未通过项直接从结构化场景结果进入待处理；重新推演通过后消失，输入已变化的旧结果先按过期处理。
工作台、场景页与发布页分别展示执行完成和通过数量；发布页的场景结果提醒不改变现有发布阻断策略。

报告的待处理与流程完成判定只统计显式未勾选的 `[ ]` 问题，升级不会把历史报告中的普通列表自动变成待办。
报告原文与原有问题仍可查阅；待处理角标按事项计数（一份报告一项），工作台同时注明报告份数与其中的问题条数。

后端（默认 127.0.0.1:8100）：

```bash
cd backend
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
./venv/bin/python run.py
```

前端（默认 127.0.0.1:5180，/api 代理到后端）：

```bash
cd frontend
npm install
npm run dev
```

不连后端时可以用前端自带的 mock 服务端（按契约路径响应，状态在内存里）：

```bash
cd frontend
VITE_API_MOCK=1 npm run dev     # 或把 VITE_API_MOCK=1 写进 frontend/.env.local
```

- 只在开发、测试构建里生效；`npm run build`（生产模式）恒为关，`src/api/mock/` 不进产物（ADR-0069）。
- 演示状态用查询串 `mock` 切换（写在 `#` 之前），如 `http://127.0.0.1:5180/?mock=projects:empty#/projects`、
  `?mock=stage:materials,evidence:off`；可用的键见 `src/api/mock/index.js` 文件头。也可以存在浏览器 `localStorage`
  的 `onto.mock` 里。
- 「对话卡片与状态」说明页（项目内页面 `chat-states`）只在开发与 mock 构建里有。

前端的路由、事件流读法与 mock 的打包约定见 ADR-0069。

本机起带登录的完整服务（不用容器；三步各开一个终端，都从本目录出发）：

```bash
# 1. auth-server（仓库根 auth-server/，127.0.0.1:5056）
cd ../../auth-server && python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
AUTH_SERVER_DATA_DIR=/tmp/onto-auth AUTH_SERVER_ISSUER=http://127.0.0.1:5056 \
  AUTH_BOOTSTRAP_ADMIN_PASSWORD='<初始密码>' AUTH_SERVER_ADMIN_TOKEN='<管理令牌>' ./venv/bin/python run.py
# 2. 前端构建产物由后端直接发（frontend/dist）：构建时给 js、css 各写一份 .br / .gz，后端按 Accept-Encoding 发；
#    assets/ 下带哈希的文件缓存一年，index.html 每次向服务端确认。前面再加反向代理时不要重复压缩、别改这两种缓存头
cd frontend && npm ci && npm run build
# 3. 后端：登录、用户管理、运维中心经业务端口
cd backend && ONTO_WEB_AUTH_URL=http://127.0.0.1:5056 ONTO_WEB_AUTH_ISSUER=http://127.0.0.1:5056 \
  ONTO_WEB_AUTH_ADMIN_TOKEN='<管理令牌>' ONTO_WEB_OPS_ON_MAIN=true ONTO_WEB_RELOAD=0 ./venv/bin/python run.py
```

- 打开 `http://127.0.0.1:8100`，用 `admin` 和初始密码登录；模型网关在「系统设置 → 模型接入」或 `.env` 里配。
- 脚本验证与脚本节点要沙箱网关（`ONTO_WEB_SANDBOX_GATEWAY_URL`），本机没有时这两项报沙箱不可用，其余不受影响；
  要全套（含网关）用 `docker compose up --build`。
- PDF、Word、Excel 转文本要连接器网关（`ONTO_WEB_CONNECTOR_GATEWAY_URL`，ADR-0073），本机没有时这些资料停在「等待转换」；
  本机单独起网关：`cd backend && pip install -r connector-requirements.txt && ONTO_CONNECTOR_CONVERTERS_DIR=../assets/packs
  ONTO_CONNECTOR_ISSUER_KEY_URL=http://127.0.0.1:8100/api/v1/connector/issuer-key python -m app.connector_gateway`，
  再给后端设 `ONTO_WEB_CONNECTOR_GATEWAY_URL=http://127.0.0.1:8120`。
- 接入数据源（ADR-0104）也走这个网关：本机起网关时再设 `ONTO_CONNECTOR_PLUGINS_DIR`、`ONTO_CONNECTOR_SECRETS_DIR`
  到可写的临时目录，装上 `PyMySQL`、`pg8000`。接口与格式见 `docs/plugin-architecture/design/data-sources.md`。

模型接入通过环境变量注入（见 `.env.example`），不落盘、不进仓库。

模型上下文约束按 配置中心「模型接入 → 上下文与自动压缩」> `.env` 中的 `ONTO_WEB_CONTEXT_*`
（见 `.env.example`，变量名与会话引擎无关）> 内置默认 逐项生效。配置页只填模型真实窗口和最大输出，
内置默认分别为 200000 和 32000；压缩窗口与触发百分比只能在 `.env` 配置，两者都没配时服务端按生效的
窗口与最大输出自动推算，使压缩前的请求仍给模型窗口留至少 10% 余量（压缩窗口向下取 10000 的倍数，
低于 CLI 下限 100000 时改推触发百分比，向下取 5 的倍数），配了任一项就完全按 `.env`。稳定引擎把
生效值转成 CLI 的环境变量注入会话（Claude 官方模型名不读窗口变量，仍按 CLI 内置窗口）。接入窗口
小于生效窗口的模型时必须配置真实窗口，否则自动压缩来不及触发，请求会因超出模型窗口被网关拒绝；
窗口更大的模型可配置以用满窗口。配置页按输入框里的值实时提示自动压缩的触发点。`.env` 改动需重建
容器（`docker compose up -d`）才生效，非法值会被忽略并在服务日志中告警。

内测引擎（Jiuwen）的窗口与最大输出在配置页另存一组，留空时同样回落 `ONTO_WEB_CONTEXT_*`，都没配时
最大输出按 `ONTO_WEB_JIUWEN_MAX_TOKENS`（默认 32000，与稳定引擎一致；输出上限更小的模型须填写，
否则请求会被网关拒绝）。引擎内置的压缩器在上下文达到「窗口 × 触发比例」
时压缩，比例按同样的 10% 余量推算，限定在 0.3–0.8（向下取到 0.01）；`ONTO_WEB_CONTEXT_COMPACT_*`
只作用于稳定引擎。两个引擎在会话里显示同样的上下文用量与「上下文已自动压缩」提示。内测引擎会话
重建（服务重启、改配置、切换会话）时优先从框架存档续接，存档里就是压缩后的上下文；存档不可用时
退回历史回放，从会话历史里最近一次压缩摘要接续，不再只靠截断的原始历史。

配置页填写模型名后会查模型上下文推荐表：命中时填入窗口和最大输出，可手改，与网关配置一起保存；
没命中时清空这两项（原值属于之前的模型）；改回已保存的模型时恢复已保存的值。推荐表只做预填，
不参与上面的生效顺序，打开配置页也不会自动改已保存的值。匹配规则：不区分大小写，忽略 `provider/`
前缀、`.` 与 `_` 写法差异和网关追加的 6 或 8 位日期后缀，其余须与 id 或表中别名完全一致。

推荐表分两层：内置表（`backend/app/services/model_context_presets.json`，随版本发布，数值取自厂商
官方文档，最大输出取官方默认值，思考与非思考默认值不同时取思考模式的）和数据目录下的自定义表
`model-context-presets.json`（同 id 整条替换内置条目，新 id 追加）。管理员可在配置页「查看或编辑
推荐表」中覆盖内置条目、恢复内置、新增或删除模型；运维也可参照数据目录下的
`model-context-presets.example.json`（每次启动按内置表重写，本身不生效）直接编辑自定义表。
自定义表改动在下次查表时生效，无需重启；文件有误时整份不生效、沿用上一次合法的结果，页面显示错误且
不能编辑。页面保存带上读取时的版本号，文件已被改过时拒绝保存，每次保存前把上一版存为同目录的
`model-context-presets.json.prev`。「停用自定义表」把文件改名为 `model-context-presets.json.bak-日期-时间`
备份，改回原名即重新启用。
聊天面板顶部的上下文环显示当前会话最近一次模型调用的已用量、
模型窗口、剩余量和距自动压缩的余量（新会话发出第一条消息前显示空环）；发生压缩时对话里插入「上下文已自动压缩」提示。
环旁边的 token 数是项目累计用量，含全部会话和已删除会话。内测引擎每次模型调用返回后就计入，
长命令运行中也会增长，被打断或服务重启时只丢正在进行的那次调用；稳定引擎每轮结束时计入。

启用登录鉴权后，用户可在「设置 → 我的模型配置」填写自己的 API Key（可选再填网关地址、
模型，留空沿用管理员配置）。个人 Key 只用于本人发送的消息：同一项目换人发消息（如管理员换了
所有者）且配置来源不同时，会话断开后用 resume 续接；本轮未结束时拒绝换人（409）。没有个人 Key 的用户、
未启用鉴权的部署，以及管理员关闭个人 Key 后，行为都与管理员统一配置时一致。个人配置不含
上下文参数，两个引擎都沿用管理员配置页的窗口与最大输出；个人模型的窗口与之不同时，以管理员配置为准。

## 会话池（方案 4.1.1）

每个活跃建模会话 = 一个 CLI 子进程（均值约 400MB）。会话池按
`ONTO_WEB_MAX_SESSIONS`（默认 12，对应 8G 内存）限制并发：超限先驱逐最久
空闲的会话，全部在跑则排队并在前端显示位次；空闲超过
`ONTO_WEB_SESSION_IDLE_TTL`（默认 600 秒）的会话被回收，下次发消息用
resume 续接模型上下文，界面无感。运行中的会话连续 `ONTO_WEB_SESSION_STALL_TIMEOUT`
（默认 1800 秒，0 关闭）没有任何模型或工具响应时判定执行超时并终止引擎，用户可以直接发消息继续；
等确认、等资料、排队和连接的时间不计入（ADR-0097）。

每个项目可有多条会话（聊天面板顶部下拉：新建、切换续聊、重命名、删除），各自保存历史与模型
上下文，但同一时刻只有一个在线引擎。往另一条会话发消息时，原会话空闲就换绑，忙则返回 409。
存储与取舍见 `docs/decisions/0013-multi-conversation-sessions.md`。

管理员改了模型配置后，空闲会话在下一条消息时断开重连（resume 续接）使新配置生效；正在跑的
一轮不会被切断：这期间发来的消息仍交给原引擎，等引擎里的轮次都结束后再断开，之后的消息按新
配置重连。

提取对象、质量检查等入口在提交期间阻止重复点击；会话连接、排队或运行期间（含代存着一条命令、
命令在等资料转文本），连续提交相同消息会返回 `409 message_duplicate`，只显示提示，不在对话区先画
再删临时气泡。提交其他消息后可以再次主动提交原命令；本轮结束、停止、取消代存的命令或发送失败后也
可以重试。代存的命令在上一轮结束后接着开始、自主构建发的每一步，不受这条限制。连接失败会清空待发
队列，避免重试时再次执行旧命令；已受理消息和失败记录仍保留在会话历史中。

服务停机时先给没跑完的轮在会话历史里写中断标记，再并发断开全部引擎，总时长控制在 25 秒内
（uvicorn 等连接关闭最多 3 秒，会话回收最多 20 秒；docker 停机宽限期 30 秒）。

决策卡或确认卡已经回复，但助手这一轮结束后仍停在原来的等待阶段时，建议条显示“已收到回答，
这一步还没继续完成”，并提供“继续”入口。同一执行还有其他问题或确认未处理时继续显示等待，
重新进入等待阶段后不沿用上一阶段的回答。状态变化会使旧的建议计算失效，避免较慢的旧结果覆盖
新状态；判断命令阶段时优先使用助手副本中的锁。服务重启也会修复历史遗留的等待回答状态。

发布页“交给助手修复”点名脚本时，平台建立脚本修复执行记录，按当前代码生成规程处理已有脚本，
不沿用上一轮场景模拟的写入范围。修复后重新运行全部验证用例并核对发布检查；缺数据等成功分支
同样要满足输出字段与类型契约。模型把残缺工具调用标记当作正文输出时，保留执行进度，符合安全
续接条件才清理模型上下文并重试一次；再次异常时明确标记本轮未完成，不当作正常成功。

引擎每次连接时在工作区写 `.onto/run/engine.json`（实例标识与后端进程号）。工具箱
`state_helper.py` 据此把命令执行锁绑定到引擎实例：同一实例的多次调用可续写锁，实例换了
（回收、重启、改配置、切引擎）旧锁即判过期，与后端是不是容器里的 1 号进程无关。容器以
`init: true` 运行，镜像也以 tini 作入口兜底，后端不再是 1 号进程。

后端直接运行工作区里的工具箱脚本（反查 `query.py`、示例注入 `seed_example.py`、Jiuwen
引擎的守卫钩子）时只给最小环境（`PATH`、`HOME`、语言区域与 Python 编码相关变量），不带
模型 Key、JWT 与各类 `ONTO_WEB_*` 凭据。

阶段提示、统一下一步与包的提示规则由后端在两轮之间注入，两个引擎同一份：每条消息送到模型前，把当前
阶段、进行中的命令、最近报告的待处理数、与界面建议条同一份的下一步建议，以及用户原话命中的包提示规则附上，
只发给模型，会话历史里仍是用户原话。业务知识信号（纠错、惯例）就是知识沉淀包的一条提示规则，没启用这个包的
项目不提示。稳定引擎经 SDK 的 UserPromptSubmit 回调，内测引擎拼在发给模型的消息前面；原来的两个提示钩子
（`session_start_hook.sh`、`knowledge_signal_probe.sh`）已退役。阶段与下一步在会话开始时必带，之后内容变了
才再带。见 `docs/decisions/0034-session-host-and-injection.md`、`0045-pack-runtime-host-wiring.md`。

每条命令（`/ontology-*`）有一份执行记录（数据目录 `exec/<项目>/`）：一轮结束命令还没做完记为等待，
打断、引擎异常结束、会话回收、停机或重启时记为在某阶段中断，对话里出现续跑卡（从打断处继续、或放弃）；
输入的资料或上游产物被改过、这一步的方法升级了时不能续跑。插件页、资料页发的命令返回任务对象，页面
显示进度条（ADR-0035）。

内测引擎的会话默认放在独立的 worker 子进程里（`ONTO_WEB_JIUWEN_WORKER`，默认 `true`）：它出错不拖垮
后端，同时在线的内测引擎会话一起结束、下一条消息重拉；设 `false` 退回在后端进程内运行（ADR-0038）。
一轮里超过 `ONTO_WEB_JIUWEN_STALL_SECONDS`（默认 900 秒，0 关闭）没有任何动静（流事件、模型调用、子任务进展；
等确认卡不算）时按出错结束这一轮，执行记为中断，建议条主推「从打断处继续」。
同一条消息里的多个工具调用并行执行（语义检查的几个部分同时跑）。agent 文件第一行写了
`<!-- onto: thinking=off -->` 的子任务（规则检查、覆盖检查）派发时关闭思考，请求里带上
`ONTO_WEB_JIUWEN_QUIET_EXTRA_BODY`（默认 `{"enable_thinking": false}`；网关不认这个字段时改成它认的写法，留空 = 不关）。
模型默认不思考（系统设置 → 模型接入 →「思考」，两个引擎都管）：关时稳定引擎 `MAX_THINKING_TOKENS=0`，内测引擎每次请求带
`ONTO_WEB_JIUWEN_QUIET_EXTRA_BODY`；打开后内测引擎每次请求带 `ONTO_WEB_JIUWEN_EXTRA_BODY`（默认 `{"thinking_budget": 16000}`，
给思考封顶，免得一次调用思考到输出上限；网关不认时改成它认的写法，留空 = 不附带）。
稳定引擎接非 Claude 模型（GLM、千问等）时，CLI 不认识这个模型，`MAX_THINKING_TOKENS=0` 不会发关闭参数，模型照常思考、不封顶；
平台经 `CLAUDE_CODE_EXTRA_BODY` 明确带上：关时 `ONTO_WEB_CLAUDE_QUIET_EXTRA_BODY`（默认 `{"thinking": {"type": "disabled"}}`），
开时 `ONTO_WEB_CLAUDE_EXTRA_BODY`（默认 `{"thinking": {"type": "enabled", "budget_tokens": 16000}}`），部署里原有的
`CLAUDE_CODE_EXTRA_BODY` 字段保留（ADR-0114）。模型名含 `claude` 或没配模型时交给 CLI 自己处理。稳定引擎一个会话共用一份参数，
agent 文件里「不思考」的标记只对内测引擎生效。

agent 自己的 `git commit` 经内核发布的 git 钩子（数据目录 `githooks/`，各项目 `core.hooksPath` 指向它）：
提交那一刻检查真实暂存区（`git add -A && git commit` 写在一行也查得到），提交说明带 `Onto-Source: agent`、
`Onto-Author`、`Onto-Packs`、`Onto-Node`；`--no-verify` 与改钩子路径会被拦下（ADR-0037）。

## 接口版本与旧路径兼容

后端接口统一在 `/api/v1` 下（契约见 `docs/api-v1.md`），错误体统一为
`{code, message, details, trace_id}`，`code` 取契约第 2 章的错误码，`trace_id` 也在响应头
`X-Trace-Id` 里。旧路径 `/api/...` 在兼容期（到 2027-05-01）经兼容中间件改写到对应的 v1 接口：
请求和响应都是 v1 的形状，响应多带 `Deprecation`、`Sunset`、`Link` 头，错误体额外带 `error`
（值同 `message`）；已删除的旧接口（评测、Studio 租约、成员、发布用的 `GET .../export?scope=package`
等）返回 `410 endpoint_removed`，`details.successor` 给出替代接口。`/api/health` 与 MCP 旧地址
永久保留。见 `docs/decisions/0021-api-v1-and-legacy-compat.md`。

## 启动自检

服务启动时、任何会话开始之前按启动恢复注册表跑一遍各模块的恢复步骤（ADR-0036）：清掉各项目 `.git`
下残留的锁，补提交上次停机时写了一半的写入（写入事务留下的意图，提交说明以 `recover:` 开头），列出各项目
剩下没提交的改动（保留原样，等所有者处理），存量数据迁移，核对装配目录，装 agent 提交钩子，把停在运行中的
对话历史补上中断标记、没回复的确认卡补失效，把没结束的执行改判为中断并放续跑卡；外部依赖探测与清扫删到
一半的项目目录放后台，做完补进报告。结果写进服务日志并留存到数据目录 `startup-report.json`，运维接口
`GET /api/v1/ops/startup-report` 可以取到，并记下上次是否正常退出。前台步骤做完之前 `/api/health/ready` 返回 503。

## 事件流

三条 SSE 流（前端用 fetch 读，令牌放请求头；SSE 与下载接口也接受 `?token=`）：对话流
`/api/v1/projects/{id}/conversations/{cid}/events`（事件 id 从 1 开始，重连带 `?after=<最后 id>`）、项目流
`/api/v1/projects/{id}/events` 与用户流 `/api/v1/me/events`（id 是 `<进程标识>.<序号>`，重连带
`Last-Event-ID`，补发不了时先发 `stream.reset` 让前端重拉快照）。每 15 秒一次心跳，令牌到期发
`auth.expired` 后关流，每个用户同时最多 8 条流。

## 元模型与写入事务

实体类型、目录、章节结构、`[[链接]]` 语法与文件名编码只在工具箱的 `onto_metamodel.py` 里定义一份，
后端与工具箱脚本共用，`GET /api/v1/metamodel` 给前端（ADR-0030）。链接里的 `#` 是锚点，解析时先按
「名称#锚点」全名找文件，兼容文件名里带 `#` 的存量条目。

网页保存、Studio 提交、MCP 写入、资料与知识条目、求解契约保存、整树回退、示例注入都经同一个写入
事务（`app/kernel/writepath`，ADR-0031）：拿项目锁、校验版本号、原子写入、刷新派生的 `index.md`，
只提交本次路径，提交说明末尾带 `Onto-Source`、`Onto-Author` 等 trailer；agent 还没提交的改动不会被
带进去。

## 助手变更集、写入范围与待处理

见 `docs/decisions/0046-assistant-changesets.md`～`0049-inbox-and-change-lists.md`、`0072-auto-merge-each-turn.md`。

- **助手在副本里改**：每个项目一个 git worktree 副本，固定在数据目录 `changesets/<项目>/assistant`（`resource/`
  是指向主线工作区的链接，`.claude` 链到主线的 `.claude`）。助手在跑时提交只在副本里；**一轮结束（成功、出错、
  被打断）自动合入成一个版本**（叠到最新主线、按实体检测冲突、在主线写一个提交），对话里一轮一张「这一轮改了什么」卡，
  只说改了什么、存成的版本和检查提示，可以**撤回这一轮**（`POST .../changesets/{cs}/discard`：写反向提交、回到上一个
  版本，之后又改过同一条时不撤并说明是哪几条）。没有「确认生效」（ADR-0072）。和你在 Studio 的修改改到同一条时这一轮
  不合入、进待处理选保留哪边。下一轮开始前、启动时补合上一轮没走到收尾的修改（升级前留下的待确认变更集启动时自动合入）。
  启动时核对副本（清残留锁、重建坏了的副本）；建不了副本时这一轮退回主线工作区。
- **检查只提示**：合入时的规则检查、包声明的提交门禁只在卡片上提示（「3 处指向第 2 段待建的内容」「1 处链接找不到
  对象」），指向蓝图里已规划、还没建的内容的链接记「待建」；Studio 保存只拦解析不了的结构，MCP 写入的引用问题只给
  `warnings`；发布时由发布门禁链拦。候选中修改过的 Python 脚本存在语法错误时，整批候选不能合入。
- **报告修复先审阅**：从报告或待处理发起的修复只允许修改所选问题定位到的资源，并绑定发起时的主线版本。
  候选通过完整检查后，先点「查看改动」，再点「确认应用修复」；也可「放弃候选」。失败、被打断、下一轮开始或服务重启
  都不会自动应用报告修复候选；修复失败后从原报告重新发起，重新核对范围。普通建模轮次仍按上述自动合入规则执行。
- **写入范围只读**：助手在跑时它正在执行的那一步声明的范围（流程节点的 `produces` / `writes`），以及这一轮已经改过的
  条目，在这一轮结束之前（合入冲突时到选好保留哪边）所有编辑器里只读，写入一律 `423 write_scope_locked`（`GET .../scope` 查当前范围）；范围外
  照常编辑。Studio 的 30 分钟租约取消。守卫只放行这一步声明的本体目录。
- **流程与下一步**：节点状态由内核按执行记录、变更集、产物指纹算（进行中、待确认、已确认、过期、需复核……），进度只数
  主线上的；界面建议条、助手回复末尾的「下一步建议」（`state_helper.py suggest`）、两轮之间的提示是同一份。
- **待处理**：`GET .../inbox` 汇总决策（含人工节点的决策卡）、续跑、合入冲突、过期、需复核、报告待处理、
  外部反馈、变更点清单；不另存状态，处理完来源一变就消失。多选问题保留所有勾选项，取消某一项不影响其他答案。
  同一项目非插件对话中已回答的登记问题，在题目和选项完全匹配时沿用答案并补写决定清单，跨对话或重启后也不重复提问；历史中未答且没有活动确认卡的问题仍保留待处理入口。
  过期的页面节点前往对应页面处理，不执行后台刷新，也不计为已处理；批量刷新跳过这些节点并说明原因。
- **工作台资料与对照**：文件拖放状态随工作台隔离，取消拖放、离开页面或切换对话后收起遮罩；资料上传卡只接收资料。
  资料映射候选的长证据文字在卡片内省略显示，保留完整文本。数据表对照在工作台提示「对不上」并直达该分类；知识包发布入口单独展示。
- **版本详情**：新增或删除的文件路径含空格时仍能读取版本改动；详情读取失败时显示错误和重试入口。

### 存量项目与异常执行兼容

- 项目列表和详情以实际工作区目录确定项目 ID，读取时不重写项目元数据。旧发布记录没有版本号时保留审计信息，
  不生成正式发布摘要，不影响项目列表或发布检查。新发布的版本号继续由知识包 Hub 分配。
- 迁移包导入保留项目内容和 Git 历史，按本部署的插件重新装配，不恢复源部署的继承约束、插件锁或运行状态。
  回退到导入前的历史内容时保持本地装配与约束；导入后的本地版本仍遵循普通回退规则。
- 增量更新等待补充依据时展示具体问题；分析明确无变更并绑定本次执行的回执后，可完成本次资料更新检查。
  旧回执、失败执行与未确认的更新不作为完成依据。
- 会话出现重复输出时的停止与单次受控恢复规则见下方「自主构建」的「异常恢复」；恢复失败保留已保存进度。

## 建模蓝图与分段建模

见 `docs/decisions/0050-modeling-blueprint.md`～`0052-slice-write-scope.md`。

- **主流程**（core 0.3.0，详设 6.8；F8 起不分段，见 ADR-0078）：资料分析 → 建模（对象、操作，规则与指标随操作一起抽）→ 校验
  → 场景模拟（启用场景模拟包时）→ 发布；指标、流程图是旁支，增量更新按需。
  存量项目跟随通道升级到 0.3.0 后按全量模式显示（一段「全部」），原来对象提取、操作提取上的已确认状态映射过来。
- **建模蓝图**：`research/blueprint.json`，只由 core 的 `blueprint.py` 写入与校验（资料分析时助手写草稿、脚本编号落盘；
  网页调整与确认由后端调同一份）。`GET/PUT .../blueprint`、`POST .../blueprint/confirm`（BP-01～03）；资料分析那一轮结束
  就合入，确认蓝图只标已确认。资料分析到蓝图为止：任何构建方式都停下来等你确认蓝图，「接下来怎么建」不由助手提问、
  也不由自主构建的策略代答。`next=L4`（按蓝图一路建完）在自主构建登记前回
  `409 autobuild_not_available`；自主构建登记后（B5b）返回开始前预览，蓝图卡底部多一个「确认，一路建完…」。
- **按段**：`GET .../flow` 的 `slices`、`slice_stages` 给每段每步的状态，建模节点给「n/m 段」；建模命令带
  `slice=<分段>`（不带时取这一步还没做完的第一段），写入范围只锁这一段的条目，守卫不让助手改别的段已有的条目。

## 自主构建

见 `docs/decisions/0060-autobuild-runner.md`～`0063-autobuild-ledger-and-review.md`、`0077-autobuild-no-budget-stop.md`。

- **开始**：已选择自主构建时，新一轮资料分析成功完成、核验通过并合入后，后端按项目策略自动接续，从提取对象开始；
  蓝图有待答问题时，先在蓝图或待处理里全部回答。核验、合入、会话空闲、配额或维护状态暂时阻塞时，平台保留待接续标记，条件满足后重新检查并启动。手动开始走项目策略（AB-01、AB-02）→ 开始前预览（AB-03，
  10 分钟内有效）→ 开始（AB-04）。蓝图草案无需另行确认。运行在自己的对话里
  （「自主构建 · 运行 #n」），同时运行数超过 `ONTO_WEB_AUTOBUILD_MAX_RUNS`（默认 2，系统设置里可改）的排队。
- **对话里切换**：输入框旁的模式胶囊点开选「陪伴建模」或「自主构建」。资料分析未完成时选择自主构建，完成后自动接续；
  已完成时选择自主构建则打开开始前预览。模式胶囊只显示构建方式，执行进度在运行条与工作过程中展示。运行中切回陪伴建模走「转为陪伴」
  （AB-08），并把默认方式改成陪伴建模。不在运行中时等同于在项目设置里改构建方式（P-13）。
  从模式菜单开始后保留当前对话和历史记录，运行条跟踪项目当前活动运行；没有待执行步骤时说明无需启动，仍可切换构建方式。
- **运行**：按蓝图逐段执行，每段新开上下文、一个变更集（来源 autobuild），每一步命令带 `slice=`；助手的确认卡、决策卡由
  策略立即作答并记进决策台账（达到阈值取推荐项，低于阈值按策略取保守项记为假设或挂起）；检查通过自动生效，产出标
  「需复核」；门禁不过让助手修，修不好挂起这一段。每段生效之后是安全点：暂停（这一步做完）、停在安全点、转为陪伴
  都在这里停。运行只在做完、叫停、出错时结束。运行中别的对话发消息、发命令回 `409 autobuild_running`，运行对话里的消息是补充说明，下一步带给助手。
  命令模板自带的产物确认（「确认无误请回复确认」）按确认往下做，不进台账；策略放行的确认不发「需要你确认」通知。
- **开始前**：构建方式是自主构建、还没有运行时，资料分析（含分段规划）里的提问同样由策略代答（`autobuild/prerun.py`）：
  达到阈值取推荐项，否则取保守项记为假设，不挂起；对话里只留一行「已自动决定」，不出卡片、不进待处理，不进台账。
  资料分析这一轮先结束，再由平台创建独立运行；页面关闭不影响接续，重启只恢复有待接续标记的执行，
  不追溯启动旧项目里已结束的分析。
- **异常恢复**：会话持续出现重复正文、推理片段或工作区与执行阶段均无进展的工具循环时，平台结束当前引擎执行。中英文长段落夹杂变化短句、正文后同时调用工具的情况也执行检测。普通对话只停止并保留进度，能安全接续的命令和自主构建步骤最多自动恢复一次；再次循环时自主构建以重复输出失败结束，不叠加发送「继续」。涉及可能有副作用的工具循环时保留执行进度，提示用户检查后继续。
- **用量**：token 按运行对话的用量事件累加，费用 = token × 模型单价表（系统设置 SY-18，没配时用引擎报的费用，都没有记 0
  并标估算），时长按墙钟；只记不拦。花费的硬上限是配额（每日、每月 token），发一步时配额用完运行暂停，补足后续跑。
- **结束后**：运行条上点「确认」（AB-19），运行条收起，构建方式回到陪伴建模。
- **复核**：待处理的「自主构建复核」里低于阈值的决定一条一项、高置信的合成一项、挂起的问题一个一项；接受、改判（往运行
  对话发重做命令，运行没结束就排到结束后）、回答挂起问题、按段撤回（反向提交，只动这一段）。台账与运行报告写进
  `reports/autobuild/<运行号>/`。
- **重启**：在跑的运行停在检查点，启动后按执行记录自动续跑（AB-05 `recovered_from_checkpoint`）。

## 治理平面

- **配置**：每个环境变量在配置注册表里声明来源优先级、校验与生效时机（`app/governance/config_registry.py`），
  不合法的值告警后回落；管理员可在 `GET /api/v1/admin/config-registry` 查看（密钥只显示引用）。
- **日志、指标、链路**：日志是 JSON（带项目、会话、执行、变更集、包版本、节点、trace id 等公共标签，
  令牌与口令脱敏），另写数据目录 `logs/`，按日轮转保留 14 天；指标与链路在进程内，运维面
  `/api/v1/ops/metrics`、`/traces`、`/logs` 查看，Prometheus 抓运维监听上的 `/metrics`。
- **审计**：每个写请求在响应之后记一条（操作者、类型、状态码、trace id、来源 IP），另有 agent 提交、
  登录、设置、运维操作等专项记录；不记文件正文与对话内容。按日轮转在数据目录 `audit/`。
- **配额**（`app/governance/quota.py`，ADR-0043）：按用户限并发会话、每日 token、每数据源每小时采集次数，按项目限每月
  token；发起一轮之前检查（发消息、页面命令、重试、续跑、Studio 转助手复核都经会话池），超限返回 `429 quota_exceeded`。用量从会话历史记账（数据目录
  `governance/quota.sqlite`），记在项目所有者名下；限额与单独设置经 `GET/PUT /api/v1/admin/quotas`、
  `POST /api/v1/admin/quotas/overrides` 管理（数据目录 `governance/quotas.json`，0 表示不限）。配额自身出错一律放行。
- **健康检查**：`/api/health/live` 只看进程（容器 HEALTHCHECK 用它）；`/api/health/ready` 探测模型网关、
  auth-server（JWKS）、沙箱网关、磁盘、git 等，关键依赖失败返回 503；`/api/health` 不变。
- **独立部署的 Auth**（ADR-0107）：auth-server 单独交付，配了 `ONTO_WEB_AUTH_URL` 时启动先等它就绪再恢复运行、接请求
  （`ONTO_AUTH_STARTUP_WAIT_ENABLED`，默认开）。每个请求验签后向 `/userinfo` 核对账号，查不到返回 `503`、不放行；
  首次登录或管理员重置密码后只能改密码、看自己的资料，其余接口返回 `403 password_change_required`，前端进改密页，
  改完用新密码重新登录。改密走 auth-server 管理接口，要配 `ONTO_WEB_AUTH_ADMIN_TOKEN`。
- **角色**：`user`、`admin`、`ops` 三种（auth-server 签发 `role` claim，每个请求以 `/userinfo` 返回的为准）。admin 管系统设置、用户、
  指定所有者、服务令牌；ops 管运维面的写操作；运维面只读接口 admin 也能看。admin、ops 都只能看
  别人项目的元数据。

## 运维管理面

运维接口 `/api/v1/ops/*` 在同一进程的第二个监听上（`ONTO_WEB_OPS_HOST`、`ONTO_WEB_OPS_PORT`，默认
`127.0.0.1:8101`，端口 0 关闭），由 `python run.py` 起。独立端口挡不住同容器的 agent，所以运维面照样
校验登录令牌与 ops 角色。`ONTO_WEB_OPS_ON_MAIN=true` 时业务面也处理运维接口：两份 compose 默认打开，
没有反代的单端口部署才用得上运维中心；有反代时在 `.env` 设 `false`（业务面上返回 404），把
`/api/v1/ops/` 转到运维监听，或者设 `ONTO_WEB_OPS_BASE_URL` 让前端直接访问。不经 compose 直接运行后端时默认关。

维护模式（`POST /api/v1/ops/maintenance`）分四步：限制（拒绝新会话，或只读：一切写请求返回 503，
运维面与登录除外）→ 排空（在线会话跑完当前这一轮后回收，超时强制断开并标中断）→ 升级 → 恢复。
另有会话池在线调整、强制断开、排空、熔断、诊断包（脱敏）、版本清单、审计导出等。

插件运维（ADR-0067）：`GET /api/v1/ops/packs` 列出各包在通道上的、项目在用的、禁用的版本；回滚通道
（`POST /packs/{名}/rollback`）只改指针，跟随通道的项目下一条消息换过去；禁用版本后新项目不能再启用它，通道指着它时
改取最新的可用版本（core 的默认版本不能禁用）；灰度只做按项目（beta 通道带比例与名单，跟随 stable 的项目按项目编号
稳定分桶），按租户回 501。熔断的包版本，它的节点暂时跳过、挡住的关卡解除。告警规则（`/api/v1/ops/alerts/rules`）
本期只登记、不评估。

## 密钥与 agent 身份

- 管理员模型 Key、个人 Key 密文与自动生成的主密钥、MCP token 库、服务令牌库都在密钥目录
  （`ONTO_WEB_SECRETS_DIR`，默认数据目录下的 `secrets/`，0700，文件 0600）；老位置的文件在启动时搬过来。
- agent 及其工具子进程以独立的非 root 用户运行（镜像里是 `onto-agent`，`ONTO_WEB_AGENT_USER`）：
  后端仍是 root，起 Claude CLI、执行 Jiuwen 的命令时切到这个用户，只保留它自己的组。工作区、CLI 的
  `HOME`、Jiuwen 工件区归这个组可写；密钥目录与数据目录其余部分它读不到。
- 两个引擎里 agent 执行的 bash 只给最小环境：后端的 `ONTO_WEB_*`、JWT、管理令牌、模型 Key 都不在里面
  （Claude CLI 自己仍拿着当前会话用的模型网关配置）。开发机不配 `ONTO_WEB_AGENT_USER` 时只做环境最小化。
- 必须配置 `ONTO_WEB_MODEL_SECRET_KEY`（至少 32 字节），没配时启动告警。备份只带密文；自动生成的主密钥
  不进备份，配置 `ONTO_WEB_KEY_BACKUP_DIR` 时每次备份单独拷一份到那里（与密文分开放）。

## 能力包、装配目录与主流程

见 `docs/decisions/0024-pack-repository-and-assembly.md`、`0025-flow-definition.md`、`0026-guard-baseline.md`。

- **包仓库**：数据目录 `packs/<名>/<版本>/`，每个版本不可修改、附 `checksums.sha256`；`packs/channels.json`
  记 stable / beta 通道指向的版本。镜像里的 `assets/workspace-toolkit` 是 core 包，启动时入库，版本号是
  清单版本加内容摘要（如 `0.1.0+3f9a1c2d`）。管理员经 `POST /api/v1/admin/packs/uploads` 上传插件包，
  静态检查通过后发布到通道；`ui/` 之外带前端代码、带凭据、名字冲突、兼容范围不符的包检查不通过。旧的
  `POST /api/settings/assets/upload` 改写到这里：没有清单的资产包当作 core 新版本，检查通过直接发布到 stable。
- **锁文件**：每个项目一份 `.onto/packs.lock`（进项目 git），记启用的包、版本与摘要；`.onto/flow.lock` 记它组装出的流程节点
  （来源包与版本、挂法、锚点、完成判定签名），两份在同一个带 `Onto-Source: plugin` 的提交里。项目设置里启用、升级、回滚、
  停用都改它，每次切换是一个已合入的插件变更集（带 `Onto-Changeset`，可用变更集的反向提交撤回）；助手的修改还没确认时，
  会改流程节点的切换回 423（ADR-0065）。
- **装配目录**：数据目录 `assembled/<哈希>/`，内核守卫 + 已启用的包按锁文件组装，锁文件相同的项目共用；
  项目的 `.claude` 是指向它的相对链接，`CLAUDE.md`、`README.md` 指向 `.claude/` 里的同名文件。
  切换用原子替换软链，装配失败项目保持原版本。
- **生效时机**：纯数据包（行业知识）马上生效；能力包在项目里没有助手在跑时当场生效，有一轮在跑时从下一条消息开始生效，
  正在进行的一轮跑完旧版本；
  跟随 stable 的项目在下一条消息前升级到通道版本。`GET /api/v1/projects/{id}/assembly` 看是否有待生效的切换。
- **启动核对**：服务启动、会话开始之前逐个项目核对 `.claude` 指向的装配目录在不在、内容对不对、和锁文件
  一致不一致，不对就重新装配；没有锁文件的存量项目写一份并提交一次。
- **守卫基线**：写保护守卫与 hooks 基线在 `backend/app/kernel_guards/`，随镜像发布、装配时注入，包删不掉；
  守卫出错一律拒绝。
- **可选能力包**（ADR-0042）：场景模拟 `trace`、知识沉淀 `knowledge`、代码生成与求解 `codegen`、图示 `diagram`、
  反馈演进 `evo`、联网调研 `websearch`、迁移复用 `migrate` 从 core 拆出，放在 `assets/packs/`，命令名不变。新建项目缺省启用
  前四个（清单 `default_on`），向导里可以改；项目设置里按项目启用、停用，停用后已有产物保留。可选包用自己的 `flow.yaml`
  往主流程上挂节点，`/ontology` 只推荐本项目启用了的命令。锁文件格式升到 2：存量项目在 core 升到 0.2.0 时一次性补上
  拆出去的全部包（能力不变）。联网调研没启用时，项目不能切到联网调研模式。
- **行业包**（ADR-0044）：`assets/packs/industry-retail/`（零售连锁，合成内容）是第一个行业包，新建项目时在向导里选。
  它的知识条目作为只读的行业层加载（项目里同名条目覆盖），`ontology_checker` 按它的声明式规则给警告；在装配目录的
  `industry/<包名>/` 下。知识沉淀包启用时，项目知识可以提名进行业包（自动脱敏后等管理员审核）。
- **扩展项与插件产物**（ADR-0040、0041）：`GET /api/v1/projects/{id}/extensions` 给左栏（内核 4 项 + 已启用包声明的页面）、
  资料子页、入口、产物类型与门禁；左栏跟锁文件走（启用马上出现、停用马上消失），页面按钮等新装配生效。包登记的
  产物（场景、示例数据、流程图、扫描报告、求解契约、业务知识）经 `/api/v1/projects/{id}/artifacts/...` 通用接口读写，
  内核按登记的格式解析、在工作区 `.onto/run/artifacts.sqlite` 建索引，不跑包的代码，也不进知识包。页面按钮经
  `POST /api/v1/projects/{id}/commands` 的 `action` 换成包里的命令；产物变化、左栏变化经项目流
  （`artifacts.updated`、`workspace.changed.artifacts`、`extensions.updated`）推给前端（ADR-0045，接线在 `backend/app/wiring.py`）。
- **包自带界面**（ADR-0055）：对话里的产物卡按包的 `views/<类型>.yaml` 里 `card` 的声明画（`title`、`subtitle`、
  `chips`、`fields`，`component` 选平台的专用卡片组件如 `flowchart`），包不带卡片代码。编辑器可以随包发布：清单
  `contributes.editors: [{id, title, ui_api}]`，视图 `detail.editor: <id>` 引用，双击产物时打开它（没有编辑器时用平台专用
  组件或通用详情）。
  - 官方包默认编译进前端，入口 `ui/<id>/index.jsx`，默认导出接 `{artifact, onClose}` 的 React 组件，随平台一起编译、
    按包懒加载，包没启用时不加载；怎么引平台模块与第三方库见下面「包作者：官方包界面代码」。流程图编辑器就在
    `assets/packs/diagram/ui/flowchart/`。
  - 上传包和声明 `ui_mode: iframe` 的官方包：`ui/` 里只能放构建好的静态资源（html、js、css、json、图片、字体），入口 `ui/<id>/index.html`，脚本写成
    外部文件。编辑器在不同源的 iframe 里跑，拿不到登录态、自己发不了请求，只能经窄接口（界面接口 1.0）：先往父窗口发
    `{onto_ui: "1.0", connect: true}` 握手，平台转交一个 MessagePort，之后请求 `{onto_ui, id, method, params}`、回应
    `{onto_ui, id, ok, result | error}` 都走它。方法有 `context.get`、`artifact.read`、`artifact.save`（就是 AR-05，助手正在改时
    如实回 423）、`chat.command`（只能发本包清单里的命令，参数是短的单行值，5 秒一条）、`theme.get`。编辑器把自己导航到别的
    页面，平台就关掉它。编辑器的只读状态随写入范围变（`context.get` 给初值，之后推 `readonly.changed`）。包名不能叫
    `ontology` 这类保留名，命令不能和已入库的包重名。合成样例在 `backend/tests/fixtures/packs/sticky-notes/`。
  - 插件隔离页面（ADR-0105，界面接口 1.1）：清单 `pages: [{id, nav: {title, icon, order}, ui: <编辑器 id>}]`，左栏出现
    `<包名>:<页面 id>`，整页就是这个编辑器的 iframe（`context.get` 里 `page` 有值、`artifact` 为空）。页面另能用
    `artifact.list`（本包产物）、`upload.list / put / delete`（清单 `uploads: [{id, title, kind: knowledge-package, max}]` 声明的
    上传位，文件落在 `ext/<包>/uploads/<上传位>/`，助手只读）、`file.download`（`ext/<包>/` 下已提交的文件，目录打 zip）、
    `studio.open`（跳到 Studio 的条目）、`command.tasks`（本页发出、还在跑的命令），推送多 `upload.changed`、`command.progress`。
    样例：`plugins/common-ontology/`（公共本体插件）。
  - `ui/` 不进装配目录。
  - 上传包可在 `contributes.pages` 声明独立页面：`{id, entry: "ui/<id>/index.html", ui_api: ">=1.1 <2.0", capabilities, read_kinds}`。
    安装并在项目启用后，平台动态生成导航并加载包内页面。平台只提供通用宿主，不预置外部插件的页面、源码或注册项。
    页面通过受控接口读取授权条目、管理本包数据、运行本包命令和批量下载。插件数据在详情页选择独立保存或纳入项目版本，见 [ADR-0116](docs/decisions/0116-plugin-data-storage-modes.md)。
  - 助手这一轮改到的产物，在「这一轮改了什么」之后各出一张卡，卡片内容按这一轮的树读（ADR-0046、0072）。
- **节点包**（ADR-0065、0066）：清单 `kind: node`，插件目录里归进能力包；只带节点声明（`flow.yaml` 或 `nodes/*.yaml`）和节点要用的
  命令、子代理、脚本、模板，上传时多一项 `node_pack` 检查。节点挂法只能是串入 `step`、旁支 `branch`、关卡 `gate`、按需
  `on_demand`，类型有四种：agent（助手执行入口命令）、script（`script: {name, inputs, output}`，内核经脚本验证网关在
  jiuwenbox 沙箱里跑，不在本机回退，标准输出写进 `output`）、human（`decision: {title, options, record}`，只出一张决策卡，
  结论写进 `record`）、external（`provider: {kind}`，本期没有证据源提供方，启用时回 `409 pack_unavailable`）。启用后从下一条
  消息开始出现在流程里；项目已经越过插入位置时显示「可补做」、不计入进度；停用后节点标「已停用」、它挡住的关卡解除；
  升级后完成判定变了，之前已确认的标「需复核」。合成样例见 `backend/tests/pack_helpers.make_node_pack`。
- **扩展项补齐**（ADR-0068）：清单还能声明界面入口 `entries`（快捷项、附加操作）、门禁 `gates`（`on: save|commit|publish`，
  commit 在写入事务提交与合入时查，publish 进发布门禁链）、视图选择 `view_choices`、配置项 `config`（进配置注册表，键
  `<包名>.<key>`）、指标 `metrics` 与告警规则 `alerts`（进 /metrics 与 O-08，规则本期只登记不评估）、只读 MCP 工具 `mcp_tools`
  （按本包产物类型列表或取一项）；包的 flow.yaml 可以写节点钩子 `hooks`（挂在已有节点前后，进节点动作与两轮之间的提示）。
- **资料锚点**：`/api/v1/projects/{id}/anchors/resolve`（EV-29）只解析 `file:` 锚点（资料文本），其余锚点回
  `resolved: false`。系统证据采集（数据源、采集任务、快照）已去掉，`backend/app/evidence/` 只剩资料转换的协议与票据。
- **主流程**：阶段、完成判定、命令前置与 `/ontology` 的下一步建议只在 core 包的 `flow.yaml` 里定义一次，
  后端进度、`state_helper.py`、`GET /api/v1/projects/{id}/flow` 都读它。「质量检查完成」= 有校验报告且
  `reports/` 下没有未处理的 `[ ]`。包可以用 `slice_steps` 往按段的节点里加步骤、用 `node_titles` 改主线节点的显示名；core 的 `aliases`
  让还没升级的包写的旧节点编号照样认。

场景本体构建随平台启动登记。新建项目选择继承时，平台自动启用该插件。继承关系图仍通过插件包导入。

### 包作者：官方包界面代码

采用默认编译模式的官方包，其 `ui/<id>/` 随平台前端一起编译，但目录在 `assets/packs/<包>/ui/`，不在前端工程里（ADR-0055 补充第 1 条）：

- 平台模块一律写 `@onto/<src 下的路径>`（如 `@onto/app/context.js`、`@onto/styles/flowchart.css`），不写指向
  `frontend/src` 的相对路径。`@onto/` 在开发服务器、单测（`frontend/tests/pack-resolve-hooks.mjs`）和镜像构建里指同一处，
  拿到的上下文、项目流、写入范围锁才和应用是同一个实例。
- 第三方库只用平台前端 `package.json` 里已有的依赖，写裸模块名（`react`、`@xyflow/react`），按平台前端解析；包里不放
  `package.json`、`node_modules`。要用新库，先加进平台前端的依赖、随平台发版；平台没有的库构建直接失败。
- 包内文件之间用相对路径，不引别的包的 `ui/`。
- 只读按写入范围锁判断（项目上下文的 `scope`、`@onto/state/readonly.js`），保存以 AR-05 的 423 为准。

上传包不适用：上传包的 `ui/` 只能是构建好的静态资源，在 iframe 里经窄接口和平台通信（见上面「包自带界面」）。

## 项目所有权

一个项目只归一个人。启用登录鉴权后，项目内容（文件、资料、会话、Studio、版本、导出发布、
MCP Token、改名/归档/删除）只对所有者开放，没有成员与只读评审。管理员不是所有者时只在项目
列表和运维中心看到元数据（名称、所有者、阶段、归档状态、创建时间、占用），可以用
`PUT /api/v1/admin/projects/{id}/owner` 指定所有者（列表卡片上的「指定所有者」）；改成自己即可
打开项目，每次指定都记入审计日志（原所有者、新所有者、操作人）。所有者为空的历史项目普通
用户看不到、谁都打不开，管理员指定所有者后才可用；服务启动时日志报告这类项目的数量与 id，
并删除各项目元数据里旧的成员表（原值先记入审计）。MCP Token 只能由所有者为自己签发，使用时
校验签发人仍是当前所有者，换所有者后旧 Token 自动失效。未启用鉴权时不区分用户，全部放开。

## 版本历史与项目元数据

项目元数据 `.onto-web.json`（所有者、项目名等）、工具状态 `.ontology-state/` 与运行期
文件 `.onto/run/` 不进项目 git：回退版本不会回滚所有者与项目名。存量项目在服务启动时
迁移一次：补齐 `.gitignore`、把这几个路径从 git 中摘除，单独提交为
「chore: 停止跟踪项目元数据与工具状态」，工作区里其他已暂存、未暂存的改动不受影响；已迁移的
项目启动时什么都不做。回退、克隆、导入（含旧版迁移包）同样保证这几个路径不被重新跟踪，
导出迁移包仍带 `.onto-web.json`（不带 `.ontology-state/`、`.onto/run/`）。

服务启动时先清掉各项目 `.git` 下上次停机残留的锁（`index.lock`、`HEAD.lock`、`packed-refs.lock`、
`refs/**/*.lock`），删除的文件记入服务日志。运行期间 git 因锁文件失败时，锁已存在超过 120 秒
才视为残留，删除后重试一次，否则照原样报错。

网页上传、替换、删除资料和改资料用途，与 Web 保存文件一样当即提交，提交里只含本次涉及的文件
和 `resource/materials.json`，agent 已暂存或未暂存的其他改动不会被带进去；删除知识条目同样只
提交该文件。旧版上传不提交，服务启动时会把资料区里还没进 git 的上传补提交一次（资料区只有网页
能写，不会带进 agent 的改动）。主线版本只计合入主线的提交（`git rev-list --first-parent`），版本号
n 从 1 开始（建项目的基线提交是 v0.1），界面显示 `v0.{n}`；版本列表分页返回全部主线版本，来源
（助手、网页、MCP、导入、回退等）优先取提交 trailer `Onto-Source`，存量提交按提交说明的前缀推断。
回退是整树恢复：目标版本之后新增的文件（含资料）一并删除，生成一个新版本，历史保留；`.onto/run/`、
`.ontology-state/` 等不随回退（ADR-0094）。助手这一轮没跑完、自主构建在跑、Studio 有草稿、主线有没提交的
业务改动或写入范围被占时不能回退，预览会列出原因；回退要带预览给的 `expected_head`，期间主线变了返回 `head_moved`。
回退后验收回执等派生状态清空，需要重新核验。版本页左栏是迭代与发布版本合在一起的历史时间线（`GET /api/v1/projects/{id}/history`）。

资料上传在服务层统一校验类型白名单（含 `.webp`）与 20 MiB 上限（前端用 C-01 下发的同一份规则）；`.doc`、`.xls` 照收，
提示另存为 `.docx`、`.xlsx`。数据 Schema 表格上传时按结构算出 Sheet 范围并存下（Excel 等网关转出文本版的那个提交里存），
可在资料区改成人工范围，范围外的 Sheet 只作参考；范围和表头预检读网关文本版与原件位置（ADR-0096）。换了文件后人工
范围要重新确认，建模命令会停下来提示。

发布用 `POST /api/v1/projects/{id}/releases`（`{commit?, degrade?}`，缺省主线最新），按提交打包：
在项目锁内确定提交，用 `git archive` 把发布要读的内容（对象、操作、规则、指标、脚本、求解契约目录，
以及资料区的 `materials.json` 和表格文件）导出成只读树，门禁与渲染都只读这棵树，工作区里没提交的
改动不进包。发布检查 `GET /api/v1/projects/{id}/publish/check` 同口径，给出门禁链（数据绑定、求解
契约静态检查、知识包结构；降级发布只放宽数据绑定）并列出这些路径里未提交的改动（资料区的 PDF、图片等
发布不读，不算在内）。发布前四个建模阶段都要有内容：资料分析（`research/`，验收未通过且还没提取对象时不算）、
对象提取（`ontology/object/`）、操作提取（`ontology/operation/` 或旧的 `ontology/logic/`）、质量检查（`reports/`），
缺了返回 `409 modeling_stages_incomplete`，网页与 MCP 都不能绕过。求解验证不再是门禁，见「知识包 Hub 与独立评测」。
网页发布时只有数据绑定没过，主「发布」按钮直接降级发布（对不上的对象不绑表，发布记录注明降级），不再另行确认。

**发布就绪（ADR-0103）**：会挡发布、降级也绕不过的问题在校验这一步修掉。校验之后平台用发布检查同一份代码
（`services/publish/readiness.py`，与 PB-01 共用 `content_checks`）再查一遍：自主构建在合入前的修复循环里交给助手，
陪伴模式在校验命令做完后以「发布检查」的名义发修复消息（最多 2 轮，你发了别的消息就不再代发）。修不掉的写进
`reports/publish-check.md`（平台维护，每条一个 `[ ]`），校验因此不算完成；之后的校验查干净了，平台删掉这份清单。

包提交到知识包 Hub 留存，版本号由 Hub 分配，见「知识包 Hub 与独立评测」。Hub 提交成功后，本地再留一份上传的包
（数据目录 `releases/`，按版本下载先读它，缺了用登录令牌从 Hub 取回），并打注释标签 `release/<Hub 版本>`，标签说明里记
Hub 的包与版本标识，版本页按它标出发布。旧项目已有同号标签指向别的提交时不再打标签，发布照常成功（ADR-0098）。
渲染由发布适配器完成（`backend/app/services/publish/`，见 ADR-0023），重构前后同一提交、同一版本
参数渲染出的包逐字节相同，由 `tests/test_publish_render_regression.py` 守住。

## 数据备份

运维中心可手动备份；`ONTO_WEB_BACKUP_INTERVAL_HOURS`（默认 24，0 关闭）控制定时备份，启动时
距上次备份已超过间隔就先补一份，再按间隔循环。备份写到 `ONTO_WEB_BACKUP_DIR`（默认数据目录下
的 `backups/`，与数据同卷；建议挂独立卷并设置该变量），保留最近 3 份，文件权限 0600。

一份备份是一个 `onto-modeling-backup-<时间>.tar.gz`，`data/` 与数据目录一一对应、`home/` 对应
`HOME`：各项目工作区（含 git 历史，按项目持锁打包）、会话历史与会话索引、Jiuwen 存档、Studio
草稿、密钥目录里的密文（管理员模型配置、个人 Key 密文、MCP token 库、服务令牌库）、包仓库
`packs/`、发布留存的知识包、变更集记录与节点状态（`changeset-state/`、`flow-state/`、`change-lists/`）、
各类设置、审计与错误留档，以及存在时的 CLI transcript（`~/.claude/projects`）。助手副本（`changesets/`）不备，
恢复后按副本分支重建，没提交的改动会丢。SQLite 库（Jiuwen 存档、MCP token 库）用 SQLite 的 backup API 拷贝，
不直接打包正在使用的库文件。知识包的正式版本在 Hub 数据卷里，单独备份（见 Hub README）。恢复时停服务，把 `data/` 解到 `ONTO_WEB_DATA_DIR`、`home/` 解到
`HOME`。

个人 Key 的主密钥不在备份里：未设 `ONTO_WEB_MODEL_SECRET_KEY` 时它是密钥目录下自动生成的
`.model-secret-key`。主密钥与加密后的个人 Key 放在同一个包里等于没加密，所以要单独保管该文件
（配置 `ONTO_WEB_KEY_BACKUP_DIR` 时每次备份自动单独拷一份），或改用环境变量提供；异机恢复时缺了
同一把主密钥，已保存的个人 Key 解不开，用户需重新填写。

## 场景与来源核验

网页保存 `ontology/scripts/*.py`（编辑原文、版本对比）时，后端先编译并核对输入契约和可确定的输出字段；失败返回错误位置，保留原脚本、描述符和历史版本，编辑器中的修改可继续修复。注释或 docstring 中的 TODO/FIXME 允许保存并提示行号。保存成功代表工作区修订已记录；无法静态确认的动态输出会提示未验证，发布前须用 `script_verify.py run` 取得当前源码及依赖的通过记录，没有时发布检查的脚本一项不通过。运行验证检查实际 JSON 输出的字段和类型，旧记录须重验。发布使用冻结的源码及对应记录，验证记录不进入知识包。

- 场景模拟由 `trace_inputs.py` 统一读取已保存确认稿，保留字段类型与尾注，派遣前及报告前核对源文件修订和初始输入回执。解析或对账失败不计通过。
- 来源核验使用 `source_extract.py` 抽取 UTF-8 文本、DOCX 正文/表格和 XLSX 单元格，返回原文件摘要与定位锚点；无法读取或定位时明确标记“无法核验”，不以新增 ID 声明或历史基线免检。
- 页面及新报告不再展示覆盖率统计，仍展示具体缺项与推演通过率；旧报告原文保留。

升级时需匹配工作区工具箱版本；旧回执保留但须重新核验。实现与兼容边界见
[`modeling-review-integrity.md`](../../docs/decisions/modeling-review-integrity.md)。

## 知识包 Hub 与独立评测

发布存到知识包 Hub，评测在独立评测服务里做。评测已移出 onto-modeling
（[ADR-0020](docs/decisions/0020-eval-removal-and-contracts.md)）：「数据评测」阶段、评测数据源、评测集、
评测编排、求解端到端验证编排和 Modeling 项目关联都已删除，阶段从 11 个变为 10 个。部署与凭据见
`deploy/README.md`「对接知识包 Hub 与评测服务」，Hub 的接口、限制与备份见 [Hub README](../../knowledge-hub/README.md)，
评测服务见 [评测服务说明](../../eval-service/README.md)。接口以 `docs/api-v1.md` 为准。

- **发布到 Hub**：发布存到当前用户在 Hub 的知识包，版本号由 Hub 分配。包操作都要统一账号登录。Hub 不可用时发布失败；
  Hub 已收下、本地关联还没写入时提示待恢复，由后台任务或原请求重试收敛。Hub 数据卷单独备份。
- **知识包共享**：项目只有所有者，共享在知识包这一层管理（发布页「知识包共享」），不碰项目权限。项目首次发布
  （含首次评测快照）后初始化所有者和共享用户的 Hub 授权；之后共享用户增删按增量同步。同步失败不会回滚已改的共享名单或
  已发布包，可在「知识包共享」查看失败原因并按用户重试。普通发布不会全量恢复其他渠道撤销的授权。管理员给项目换所有者时，
  给新所有者排一次授权，旧所有者留作共享用户（可以手动移除）。
- **共享授权的账号核实**：新增授权用已配置的统一账号目录核实账号，沿用账号服务当前「username 即 JWT sub」的契约，
  要账号管理凭据 `ONTO_WEB_AUTH_ADMIN_TOKEN`。Hub 授权仍按可信 issuer + sub 校验，服务身份不能代替当前用户的包权限。
  Hub 授权包含全部版本读写、授权管理及整包删除权限，所有授权用户权限相同，最后一名不能撤。
- **删除项目与 Hub 包**：删除项目默认保留 Hub 包。勾选「同时删除本项目发布的知识包」并确认消费和评测不再使用后，
  先调用 Hub 的 DELETE 接口完成整个本体的物理清理，再删除项目。远端失败保留项目和删除进度，再次操作可重试；不会删除其他
  本体、外部备份或已安装副本。Hub 删除已完成而本地删除失败时，再次确认可继续本地删除。删除处理中或已删除时，
  该项目的发布与共享修改返回 409。
- **已发布版本**：发布页和项目卡片菜单的「已发布版本（知识包评测）」，列出当前用户在 Hub 上可见的、这个项目所在包的
  版本（含别人发布到同一个包的），每行可与其他版本对比、发起评测、下载；发布成功后自动打开。
- **从 Hub 导入**：项目列表「导入已有知识包 ▾ → 已发布知识包」可选自己在 Hub 上的包和固定版本，导入为本地项目继续修改，
  之后发布沿用原包身份。
- **版本推荐状态**：已发布版本保留「已通知下游」或「已停止推荐」状态及停止原因，刷新后仍可见；读取推荐状态失败时禁用推荐操作，版本列表和下载仍可用。
- **对照项提交状态**：数据表对照弹窗从当前对话历史恢复提交状态，支持较早分页记录。助手运行时显示「已提交给助手」，结束后未解决的条目可以「继续处理」，并保留「不需要」等用户决定入口。发送失败或消息撤回后可重试。弹窗随项目变更刷新，已有对照结果中的缺数据会直接提示，无需等待所有必需步骤完成。
- **版本对比**：发布页「知识包版本对比」或已发布版本里的「与其他版本对比」，把两个 Hub 版本（当前用户可见的都能选）
  或临时上传的知识包只读对比，逐文件看差异；读结果时回 Hub 复核读权限，要统一账号登录。上传的包不导入工作区。对比在子进程里解析，比较数据在数据目录
  `package-comparisons/`，24 小时自动清（备份可排除）；上限用 `ONTO_COMPARE_*` 调，常用的有
  `ONTO_COMPARE_MAX_ARCHIVE_BYTES`（50 MiB）、`ONTO_COMPARE_MAX_UNCOMPRESSED_BYTES`（200 MiB）、
  `ONTO_COMPARE_TASK_TIMEOUT_SECONDS`（60），完整列表见 ADR-0095。
- **发布前结构自检**：发布检查和提交 Hub 前，按正式发布的参数导出知识包，用 consumer 的导入规则检查
  （规则副本在 `backend/app/services/consumer_package_rules/`，来源与同步步骤见其中的 `PROVENANCE.md`）。
  consumer 会拒绝的包列在发布检查的「知识包结构」一栏，不能降级发布。consumer 调整了数量上限时，在本服务
  设同名变量：`ONTOLOGY_OBJECT_MAX_COUNT`（默认 1000）、`ONTOLOGY_OPERATION_MAX_COUNT`（500）、
  `ENTITY_ATTRIBUTE_MAX_COUNT`（300）、`ONTOLOGY_OPERATION_MAX_CHARS`（30000）。consumer 把 `objects/index.md` 目录也当一个
  实体数属性，对象数实际不能超过 `ENTITY_ATTRIBUTE_MAX_COUNT`。
- **求解验证**：迁到评测服务，发布只受求解契约静态检查与结构自检约束。当前求解契约修订没有通过的求解验证时，
  发布要确认「求解能力尚未经端到端验证」（MCP 发布带 `solver_unverified_acknowledged: true`），否则返回 409。
  发布后在评测页面以「求解验证」类型对该版本执行。
- **评测入口**：已发布版本里的「评测」在新窗口打开评测页面，只带 Hub 包和版本引用，不自动执行，地址里没有
  令牌和项目 ID；登录经 `postMessage` 只交给评测地址的来源。地址只由 `ONTO_WEB_EVAL_PUBLIC_URL` 决定，
  空则用与工作台同主机的 `http://<主机>:5180/evaluation/`；填写时须为与工作台不同源的 http(s) 完整地址，
  不含账号和查询参数，路径固定 `/evaluation/`，HTTPS 工作台必须配 HTTPS 评测地址。
- **对象关系导出**：两种变体都保留关系原名称和完整语义声明，包括端点没绑定物理表的概念关系。缺失端点、
  显式关联字段不在两端属性清单里，导出前拒绝（发布检查逐条列为 `relation_structure_invalid`，带对象与行号，
  发布返回 422），避免结构错误在规范化时静默丢失；合法自关联及同名不同字段对的关系保留。同一条关系在两端
  对象里各写一次（对象模板的写法）或同一端写了两遍，归并成一条，发布不做重复关系检查。不影响生成、
  编辑路径的关系命名提示和脚本安全校验。
- **评测服务调用本服务**（路径固定，不随 `/api/v1` 改名）：
  - `GET /api/hub/package-projects?ontology_id=…`，带用户令牌：每次 1 到 20 个包，返回本人可访问、关联到
    这些包的项目名，每包最多 5 个并附总数；
  - `POST /api/internal/evaluation/notifications`，请求头 `X-Evaluation-Service-Token` 等于
    `ONTO_EVALUATION_SERVICE_TOKEN`：评测完成通知，先落盘再应答，评测侧重试到收到 2xx。
- **评测要统一账号登录**：本地模式下发布记录不出评测列。
- **评测优化**：由知识包数据飞轮做（见下一节），工作台没有单独的「评测优化」入口。
- **旧评测接口**：建模服务不提供数据评测接口（develop !640），旧版评测记录已删除，工作区里已有的 `reports/eval-*.md` 留在文件树中；旧接口返回 410。

ADR-0020 定下的三份契约随 Hub 与独立评测退役：包出（X-01 发布列表）、验证回执（X-04、求解候选包）、
外部反馈（X-05，`feedback.write`）。评测结果改由数据飞轮导入工作区（ADR-0108）。

**服务令牌**（API 契约 1.3、X-06）：管理员在 `/api/v1/admin/service-tokens` 签发（`POST`，请求
`{name, scopes, project_ids?, expires_in_s?}`，明文只在响应里出现一次）、列出（`GET`）、吊销（`DELETE /{id}`）。
令牌形如 `onto_svc_…`，只存 SHA-256 摘要（数据目录 `service-tokens.json`，0600），和项目的 MCP token 分开签发、
分开存储。权限范围只剩 `releases.read`（PB-05～PB-07 按版本读发布记录、包清单、下载）；`project_ids` 限定项目（不传为全部），
`expires_in_s` 设有效期（不传为不过期）。服务令牌用在别处一律 401。

**评测产物导入**：飞轮开始优化时，把这一轮的报告（`reports/eval-<日期>-<时间>-<后缀>.md`）、完整回答（同名 `.answers.json`）
和优化建议（`reports/optimization-<日期>-<时间>-<后缀>.md`）写进工作区并单独提交（`feedback: 评测优化导入 …`，只提交这几个文件），
评测上下文放 `.ontology-state/eval-service/`（不进 git），同一修订不重复导入。`/ontology-evolution` 与 `check_eval_generalization.py`
在基础建模能力 0.6.2 里，默认读最新的 `reports/eval-*.md`。

**升级迁移**（启动时一次性、幂等）：各项目 `.ontology-state/eval-data/` 里评测上传的数据表，凡有 Sheet
被对象的数据绑定用到（声明或推断），复制进 `resource/excel/` 并在 `materials.json` 标为 `schema`，
单独提交（只提交这些路径）；随后删除 `.ontology-state/` 下的评测上传表与项目元数据里的 Modeling 关联字段
（`eval.json` 留着不读；旧求解验证用例保留，在求解页只读导出，见 API 契约 SV-05），最后删除数据目录下的评测数据源配置（`eval-data-sources/`，含连接密码）
与 Modeling 清理队列。单个项目迁移失败只记运维错误日志，下次启动重试；数据源配置不等它，照删。

升级后注意：

- **资料分析验收回执会整体失效一次**：验收指纹含评测上传的数据表（以及 `materials.json`），上传过
  这类表的项目迁移后指纹对不上，验收状态回到「待核验」（原因：源资料已改动），需要重新跑一次资料分析
  验收（`research_checker.py`）。对象已提取的项目只显示待核验提醒，不挡后续阶段；没上传过评测数据表的
  项目不受影响。
- 工具箱的表登记脚本更名为 `table_profile.py`（`--headers`、`--profile`、三方对账），旧名
  `check_eval_data.py` 保留一个版本转发；`mock_to_eval_seed.py` 已删除。
- 不再读取的环境变量：`ONTO_WEB_MODELING_URL`、`ONTO_WEB_MODELING_TOKEN`、
  `ONTO_WEB_MODELING_ASSOCIATION_URL`、`ONTO_WEB_MODELING_ASSOCIATION_TOKEN`、
  `ONTO_WEB_MODELING_CLEANUP_TOKEN`、`ONTO_WEB_MODELING_CLEANUP_INTERVAL`、
  `ONTO_WEB_EVAL_MAX_CONCURRENT_ROUNDS`。

## 知识包数据飞轮

数据飞轮按当前用户、当前项目承接独立评测服务的结果。只有项目所有者能用，归档项目只能查看。接口以 API 契约 3.21b 为准，
取舍见 [ADR-0108](docs/decisions/0108-knowledge-package-data-flywheel.md) 与 develop 的
[ADR](../docs/decisions/2026-11-05-knowledge-package-data-flywheel.md)。有两个开关：

- 「自动化处理优化建议」：收到当前版本的评测报告和优化建议后，提交回退快照，经会话宿主让建模助手按
  `/ontology-evolution <报告> --flywheel` 修订知识内容；助手正忙或自主构建运行中时等下一轮。变更集合入主线后执行发布检查
  （数据绑定、求解契约、发布就绪）。
- 「自动化确认发布与发起评测」：检查通过的优化结果发布为 Hub 正式版本，再沿用触发这次优化的评测配置（同一评测集、数据源、模型与并发）
  评测新版本。发布按主线最新提交导出，检查之后主线又有提交时不发布，停在「候选内容已变化」。仍有用例未通过时，结果作为新的运行进入下一轮；
  评测集全部用例判为通过（待人工判定的不算）后停止。连续自动处理不超过设置中的 1、3 或 5 轮（默认 3 轮），也可选无限次（每轮都发布正式版本），
  评测集全部通过或手动确认一次优化后重新计数。开关关闭时，发布和发布后的评测都要用户逐次确认。
- 用户反馈：包负责人在评测服务「用户反馈」中确认交给建模的反馈轮次，同样作为运行进入飞轮。反馈可以针对旧版本：不会因版本不一致过期，
  优化时按 `/ontology-evolution <报告> --flywheel-recheck` 先逐条核对当前版本是否仍存在这些问题，只修改仍存在的；都已不存在时不修改，
  助手写下“已全部解决”的结论后运行记为「最新版本已解决」，并用用户本人的登录回写评测服务（结果 `resolved`）。反馈没有评测集，
  发布后不发起评测，也不计入连续自动处理轮数。

两个开关在用户在场时向对应服务登记委托：任一开关登记评测服务（读取本知识包的评测结果），发布开关另登记 Hub（只能发布本知识包的正式版本），
并把浏览器的刷新令牌经 `X-Refresh-Token` 交给评测服务，用于页面关闭后发起评测；用户在任一设备退出登录或改密码后，这份登录作废，
新版本要确认后才评测，在飞轮中重新授权后恢复。Hub 一侧复用 MCP 发布的发布授权（`/api/package-delegations`），后台每次请求现签授权头。
建模服务只保存评测服务的委托句柄和 Hub 的登记编号，不保存用户令牌；关闭开关立即停用委托并通知服务销毁；服务暂不可达时每 5 分钟重试撤销
（评测服务在后台重试；Hub 只接受用户本人的登录撤销，在用户打开项目时重试）。有效期可选 1、3、7、30 天或无限制，从用户最近一次打开项目算起；
后台每 15 秒推进一次。后台只代未归档项目的所有者执行：管理员不登记委托；项目被删除、归档或转移后，后台撤销原所有者的委托。
不新增部署变量，沿用 `ONTO_WEB_EVAL_URL`、`ONTO_EVALUATION_SERVICE_TOKEN`、`ONTO_HUB_URL` 与 `ONTO_HUB_SERVICE_TOKEN`。

评测数据源会导入 Neo4j 图数据时，只有评测图范围内正是上一轮评测导入后的原样数据，评测服务才自动删除并重新导入；否则评测停下，
由用户在确认评测时一并确认删除，后台不会代为确认。

启用了求解契约的知识包，飞轮只在当前求解契约修订已有通过的求解验证时发布，不代用户确认“求解能力尚未验证”。项目转移前后另一位用户的飞轮
正在优化或发布时，不启动新的优化，也不发布、重新检查或回退；网页发布页与 MCP 发布不受此约束。评测优化的处理结果只对飞轮开始的优化回写，
在用户打开飞轮时用其本人的登录回写。`/ontology-evolution` 在基础建模能力 0.6.2 里，更早装配的项目要重新装配，否则开始优化回
`pack_not_enabled`。

## 测试

```bash
cd backend && ./venv/bin/python -m pytest tests/
cd frontend && npm test && npm run build
```

转换器与连接器网关的测试要转换库（`backend/connector-requirements.txt`，只装进网关镜像）：没装时 `test_f4a_converters.py` 和网关测试里用真转换器的那条跳过，
Linux 全量用装了它的测试镜像。

CI 请在完整仓库检出目录运行，不要把 `onto-modeling/` 压平成临时目录：答案字段跨仓测试读取
配套 `agent-solution` Consumer（见 [配套测试说明](deploy/cross-repo-tests.md)）；历史测试仍需本仓
`consumer/backend/`，其余测试还会读取 `Dockerfile`、`plugins/`、`assets/packs/`、
`frontend/build/` 和后端 fixtures。前端必须使用 `npm test`，由它加载 `@packs/`、`@onto/` 的解析钩子。

已装好前端依赖和后端测试依赖的 Linux 执行器，可在仓库根执行：

```bash
export CONSUMER_TEST_BACKEND=/path/to/agent-solution/common/knowledge-scaffold/consumer/backend
export CONSUMER_TEST_REVISION='<配套消费提交的40位SHA>'
PYTHON=/path/to/test-venv/bin/python bash modeling/onto-modeling/deploy/run-tests.sh all
```

`PYTHON` 替换为执行器现有测试环境中的 Python（默认 `python3`）；脚本不安装依赖。
可选 `frontend`、`backend` 或 `cross-repo` 单独运行。JUnit 报告默认写入仓库根 `.tmp/onto-modeling-tests/`，
用 `ONTO_TEST_REPORT_DIR` 覆盖。环境预检失败立即退出；套件失败返回非零，`all` 模式仍会执行另一套件。
入口的回归检查为 `python -m pytest modeling/onto-modeling/deploy/test_run_tests.py -q`。

如果流水线仍调用仓库外的 `/opt/run_tests/runTestsNew.sh`，需要把其中建模测试的复制和执行步骤
改为调用以上入口，并收集对应 JUnit 文件；仅更新仓库不会改变外部脚本。

## 构建与部署

完整安装和升级统一部署 Consumer、知识包 Hub、Onto Modeling、独立评测四个必需服务，顺序是
Consumer → Hub → Onto Modeling → 评测：仓库根 `deploy/build.sh` 产出含四者的完整离线包，`deploy/deploy.sh`
部署（源码树或解压后的发布包均可）；`--onto-modeling-only` 只部署本服务，不碰 Hub 和评测。分离安装脚本的
`--consumer-package`、`--onto-modeling-package`、`--knowledge-hub-package`、`--evaluation-package` 四项必填。
安装入口须与发布包版本一致，见仓库根 `deploy/README.md`。

```bash
./build.sh <version> [amd|arm]     # 产出 dist/onto-modeling-<version>-linux-<arch>.tar.gz
# 首次：Hub 服务凭据（compose 缺了起不来）
grep -q '^ONTO_HUB_SERVICE_TOKEN=..*' .env 2>/dev/null || printf 'ONTO_HUB_SERVICE_TOKEN=%s\n' "$(openssl rand -hex 32)" >> .env
docker compose up --build          # 本地从源码起本服务（onto-modeling + auth-server + 两个网关）
```

本地单独起时连不到 Hub 与评测服务，发布和评测入口不可用；要联调就用仓库根 `deploy/deploy.sh` 起整栈。

离线包里有两个镜像：onto-modeling、连接器网关（`onto-modeling-connector-gateway`，同一个 Dockerfile 的
`connector-gateway` 目标，只装 `backend/connector-requirements.txt` 里的转换库，见 ADR-0073）。Auth、Hub 与评测服务各自独立交付，
不在本包里（ADR-0107）；源码 compose 仍带一个 auth-server 供本地联调。

依赖复用（需 BuildKit，Docker Desktop / buildx 默认开启）：

- pip 索引源默认华为云 PyPI 镜像，可用 `ONTO_MODELING_PIP_INDEX_URL`（或 `PIP_INDEX_URL`）覆盖，
  例如 `ONTO_MODELING_PIP_INDEX_URL=https://pypi.example.com/simple ./build.sh <version>`；
- 宿主 pip 运行在 Python 3.11 及以上时，构建脚本先把目标平台 wheel 供应到 `vendor/wheels/`
  （含约 100MB 的 claude-agent-sdk，命中宿主缓存则零下载），镜像内经 bind mount 作为 find-links，
  索引不可达时兜底；宿主 Python 更低时环境标记无法按 3.11 求值、供应不完整，脚本跳过这一步，
  避免大包在宿主和镜像内各下一遍；
- 运行镜像基于 `python:3.11-slim`、前端构建用 `node:22-slim`，与 auth-server /
  consumer 同基础镜像，复用已拉取的层；
- npm 与 pip 均挂 BuildKit 缓存，同机重复构建不再重新下载。

目标机部署流程与容量规划（含 AVX 预检、降级兼容包）见 `deploy/README.md`。

### 构建进度提醒与 HTTPS

构建跑完一步、agent 提问或请求确认、构建出错时，如果用户不在工作台页面，
前端会弹出系统通知，并让标签页标题和图标按提醒色闪烁。浏览器只允许 HTTPS 或 localhost 页面弹系统通知：
用 HTTP 加 IP 访问时只有标题和图标闪烁，设置页“通知”里会提示原因。需要系统通知时请为工作台配置 HTTPS。
提醒只覆盖标签页当前显示的会话；同时跟进多个项目时，每个项目各开一个标签页。

## 项目级本地 MCP

在项目设置的 MCP 页面创建 Token 并复制 Read / Change 地址。MCP 直接读写当前
Onto 工作区，新建、导入和克隆项目无需额外关联。

- HTTP：`/api/v1/onto-mcp/{project_id}/{read|change}/mcp`。
- SSE：`/api/v1/onto-mcp/{project_id}/{read|change}/sse`。
- 已经配好的旧地址 `/api/onto-mcp/...` 永久保留，行为相同。
- Token 通过 `Authorization: Bearer <token>` 传递，按项目隔离；读、校验、保存
  分别要求 `ontology.read`、`ontology.change.validate`、`ontology.change.apply`。
- 写操作必须提供最新 `expected_revision`；修改保存到本项目的 Git 工作区。
- 规则异步修改：`submit_ontology_rule_change` 提交规则新增、修改或删除，返回 `job_id`；
  `get_ontology_rule_change_status` 查询状态与六阶段进度，两者均要求 `ontology.change.apply`。
  原同步工具保留。调用端需保存任务 ID、轮询并在终态后重新读取规则；详见
  [异步规则修改协议](docs/decisions/onto-mcp-rule-change-jobs.md)。
- 版本：`list_project_versions` 列版本，`preview_project_version_revert` 预览回退，
  `revert_project_version` 带预览给出的确认令牌回退（权限 `project.version.revert`）。
- 发布：`preview_package_publish` 预览，`publish_package_version` 发布到 Hub（求解能力未验证时须带
  `solver_unverified_acknowledged: true`），`get_package_publish_status` 查发布状态（权限 `package.publish`）。
- 默认按访问工作台的地址生成 MCP 地址。反向代理部署可选用
  `ONTO_WEB_MCP_PUBLIC_BASE_URL` 指定公开地址，例如 `https://example.com`。

设计与兼容边界见 [本地 MCP 设计说明](docs/decisions/onto-local-mcp.md)。

## 规则的原始资料来源

规则文档在「来源」之后有「原始资料来源」一节，逐条写资料的 `resource/` 路径和定位锚点（`#L12`、`#p:12`、
`#table:1/row:2/cell:3`、`#sheet:规则!B3`），取自资料分析报告的来源位置和出处，合并去重。指标、对象、操作
不加这一节，存量规则不自动补，重做提取后带上。主服务不解析原件（ADR-0076）：网关转出文本版时在文末记下每行在原件里的
位置（Word 段落与表格行、Excel 工作表与单元格、合并区、PDF 页），助手和主服务都按它给出、核对和定位原件锚点
（ADR-0093）。转换器升级后，老项目的文本版在启动时重转一次补上位置。

- 知识包预览、报告原文、版本页查看文件和 Studio 详情里，这些路径显示为芯片，点开定位到资料原文的对应位置；文件已删除时
  芯片置灰，锚点失效时提示并显示开头；原文上方有「返回 <文档名>」。PDF 和图片在平台内打开，其他格式给下载入口。
- `research_checker.py` 同时核对出处：文件不存在、锚点找不到、省略文件路径都不放行。
- 发布包里规则正文原样带出，consumer 按 Markdown 显示这一节，不提供跳转。

## 字段字典与结构化编辑

数据表模式支持按行声明字段 Key、中文名和类型的字段字典。对象属性使用字典里的 Key、中文名和规范类型；
中文名可以重复，Key 必须唯一。目录和统计页只作参考，“必填”不会被推断成主键，未声明主键时仍保留缺失提示。
数据表对照报告中的成功绑定项不计为错误，“数值”和“数字”按同一规范类型核对。

Studio 结构化编辑读写完整的描述章节，保存后重开保留多段和长文本；图谱继续使用简短摘要。
迁移包导入的内容确认页按包内实际条目显示对象、操作、规则、指标和脚本数量。

## 对象关系的身份与重复检查

关系身份是规范化后的“源对象、关系名、目标对象、源关联字段、目标关联字段”。源对象和目标
对象的文件各声明一次是同一关系的两端描述，合并为一条；同一文件里再次声明身份相同的关系
才算重复，拒绝导出，并同时提示首次声明和重复声明的源文件及行号。同一对对象允许存在同名
但关联字段不同的关系。箭头括注和标准表会解析为相同的字段对；未写字段按空字段对比较，
不从其他声明补猜。知识包导出和发布前结构检查使用同一规则。

允许自关联；自关联的重复声明同样按上述完整身份检查。图模式有明确字段时按字段值
建立关联，未写字段时沿用同表同一行的关联语义。

Studio 图接口 `GET /api/projects/{pid}/studio/graph` 中对象之间的关系与导出用同一套身份：源对象、
关系名、目标对象和两端关联字段都相同才算同一条。两端重复声明只画一条；名称或关联字段不同的关系
各画一条，同一对对象的同名关系在边标签里注明字段，如 `上级仓区（parent_area_id → area_id）`。
同一对节点之间的多条关系画成分开的弧线。对象类型自关联（如仓区的上级仍是仓区）同样返回，画成节点
上方带箭头的环线，多条环线由内到外嵌套。导出不认的声明（如关联字段不在属性清单里、旧产物
「# 文档名 + ## 关联对象」里的写法）退回逐行扫描：同方向已有正式关系时不再显示，否则显示一条；
自关联不走这条退路。正文里提到对象自己、操作调用自己等自引用不成边。

正常关系会在导出、导入后保留；存量关系名称包含端点名称或基数时仍可导出。
实现和验证范围见 [issue #367 修复记录](../../docs/issue-367-regression-review.md)。

## Studio 图谱的对象关系

Studio 图接口 `GET /api/v1/projects/{pid}/studio/graph` 中对象之间的关系与导出用同一套身份：源对象、
关系名、目标对象和两端关联字段都相同才算同一条。两端重复声明只画一条；名称或关联字段不同的关系
各画一条，同一对对象的同名关系在边标签里注明字段，如 `上级仓区（parent_area_id → area_id）`。
同一对节点之间的多条关系画成分开的弧线。对象类型自关联（如仓区的上级仍是仓区）同样返回，画成节点
上的环线，多条环线由内到外嵌套。导出不认的声明（如关联字段不在属性清单里、旧产物
「# 文档名 + ## 关联对象」里的写法）退回逐行扫描：同方向已有正式关系时不再显示，否则显示一条；
自关联不走这条退路。正文里提到对象自己、操作调用自己等自引用不成边。

## Studio 表格的最后更新时间

Studio 表视图在「名称」后有「最后更新时间」列（精确到秒，可排序）。已提交的文档取最后一次改动它的提交时间，
同内容重复保存不产生提交、时间不变；已写入工作区但未提交的取文件修改时间；纯移动或改名不算更新，Studio 草稿
和编辑器里没保存的内容不算。git 不可用时整列显示 `—`。时间在条目列表（ST-03）每行的 `updated_at` 里，`sort=updated`
按它排序。

## Studio 表格的规则筛选

规则的责任部门、维护人有两种写法，结果合并去重：
- 规则文档末尾的「责任部门」「维护人」两节，多个值用顿号或逗号分隔，写「无」（可带括号说明）或留空算
  未填写。规则提取只照抄资料里明确写出的部门和维护人，资料没写就填「无」；用户可在 Studio 结构化
  编辑里补填。存量规则不自动补这两节。
- 正文任意位置的登记行，如备注里写 `维护部门：合成仓储组；维护人：测试员甲`。部门认「责任部门」
  「维护部门」，维护人认「维护人」；标签前须是行首、空白或标点，「设备维护人：」这类业务描述不算。

Studio 表格上方的类型选「规则」时，「最后更新时间」后多出「责任部门」「维护人」两列，表头漏斗可多选
并含「未填写」，点「确定」生效；切到其他类型时，这两列和它们的筛选条件一起去掉。「最后更新时间」
表头可按日期范围筛选（起止两天都包含，按浏览器时区），对所有类型生效。类型、责任部门、维护人、更新
时间各自生效，组合使用时取交集，再与搜索叠加。选中条目时表格留在左侧不卸载，筛选和排序保持不变；
离开表格页再回来时恢复默认。部门和维护人取自 `GET /api/v1/projects/{pid}/studio/entries`（ST-03）
规则行的 `departments`、`maintainers` 字段。

## 当前状态

已有：项目生命周期（创建/导入向导（已发布知识包与工作区内容格式自动识别，识别不出
或解析为空时拒绝导入）/导出（含按提交发布知识包到 Hub）/克隆/归档/永久删除，项目只归
所有者，管理员只看元数据并指定所有者；新建/导入/重命名/克隆时校验任务名称，重名给出候选名）、
资料上传（分类/替换/变更提醒）、Agent 会话编排（会话池 +
排队 + 空闲回收 + resume 续接、流式消息、确认卡、打断）、hash 路由与深链、文件树
（树内搜索）/ markdown（语法高亮/代码复制/mermaid 主题联动）、drawio 预览与
在线编辑（官方 drawio 离线 webapp）、Excel 预览、HTML 沙箱预览、`[[链接]]`跳转、
文件编辑乐观并发（Web 保存即版本，冲突走合并对比）、「历史」时间线（迭代与发布版本合并）/回退/标记、
Studio 三视图（图/表/条目 + **结构化编辑：schema 表单、草稿区、助手写入范围只读、
确定性检查分流**）、助手变更集（每轮自动存成版本 / 撤回这一轮）与待处理汇总、报告逐条评审（编号勾选/逐条修复）、模拟分支卡、业务知识
沉淀（对话一键入库 + 知识库管理页）、六种反查面板、挂卡重复计数与取消出口、
单轮成本/缓存命中展示、回收站恢复（仅旧版软删除留下的存量条目）、登录鉴权与账号改密、设置中心独立页
（模型/MCP 测试连接与按项目启用/权限模式/jiuwenbox 沙箱连接状态）、能力包按项目启用/升级/回滚、
代码生成脚本必做运行验证（经脚本验证网关在 jiuwenbox 沙箱中执行，不可用时在容器内执行，未验证的脚本不能提交）、
运维中心（用量/审计/
备份定时调度/用户管理/会话池/健康页/回收站）、离线交付包构建与部署链、
consumer 同源色系。

未做（后续分段）：pixi.js 大图渲染完整路径（现为 xyflow + 大图降级模式）、
代码生成链评审页的专属候选格式。
