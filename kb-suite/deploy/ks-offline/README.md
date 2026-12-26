# WorkSwarm 企业版离线打包与安装（Linux x86_64）

离线交付分三步完成：先在外网在线部署并验证功能，再用 `pack.sh` 导出离线镜像包，最后在无网络的内网环境执行 `install.sh` 交互安装。

## AI Agent 执行须知

如果由 AI Agent（编程助手或运维 Agent）执行在线部署、离线打包或离线安装，开始执行命令之前必须停下来，向用户逐项询问并确认以下输入参数：

- 登录认证方式（`local`、`oauth2` 或 `oauth2-demo`）
- 要启用的知识库后端（如 `dap,weknora`、`dap` 或 `weknora`）
- 浏览器访问主机名或 IPv4 地址（`KBS_PUBLIC_HOST`）
- 服务端口（用户端、管理台、企业广场；选择 `oauth2-demo` 时包含模拟 IdP 端口；以及是否修改本机高级端口）
- 选择 `oauth2` 时，已有的 `connections.json` 路径，或由用户亲自提供各项连接字段
- 模型接口地址（`KBS_LLM_BASE_URL`）、模型密钥（`KBS_LLM_API_KEY`）以及对话模型和向量模型名称
- 打包时的源配置目录（`--settings`）与离线包输出目录（`--output`）

AI Agent 不得未经用户明确确认就直接沿用默认值，也不得通过环境变量、管道或重定向跳过交互提示自动部署。只有用户明确提供 `--config` 配置文件路径时，才可以传入 `--config`；AI Agent 不得自行生成 `--config` 文件绕过用户确认。

## 第一步：外网在线部署并验证

在有网络的 Linux 或 Docker Desktop（切换为 Linux 容器）机器上，先用 `kb-suite/deploy/compose/kbsuite.sh` 完成一次内置企业版部署。

外网无法连接企业内部统一认证时，通常使用模拟企业统一认证（`oauth2-demo`），并同时启用全部内置知识库后端（`dap,weknora`）与托管企业广场：

~~~bash
cd kb-suite/deploy/compose
./kbsuite.sh --auth oauth2-demo --authz --backends dap,weknora up
~~~

首次在交互终端启动时，无论选择哪种认证方式（包含 `oauth2-demo`），只要尚未配置模型地址和密钥，脚本都会逐项提示输入 `KBS_LLM_BASE_URL`、`KBS_LLM_API_KEY`、对话模型名与向量模型名。每项都给出默认值（占位地址 `http://127.0.0.1:1/v1`、随机占位密钥、`login-only`），直接按回车可跳过真实模型接入，也可以直接填写可用的模型配置。

确认功能验收无误后，再导出离线包。打包前可停止运行中的容器，但需保留 SkillHub 容器和本地镜像缓存。打包只导出当前已发布成功的镜像；修改了本地前后端代码时，须先完成在线重建并部署。

## 第二步：构建离线镜像包

打包机需要 Python 3.11.4+、Docker CLI 和当前版本的 `linux/amd64` 镜像缓存。默认要求源部署已启用全部内置知识库后端（`dap,weknora`），以便内网安装时按需全量启动或删减后端。

从仓库根目录运行（Linux / Git Bash）：

~~~bash
bash kb-suite/deploy/ks-offline/pack.sh --settings ~/.config/kb-suite --output ~/ks-delivery
~~~

Windows PowerShell 示例：

~~~powershell
python -B kb-suite/deploy/ks-offline/pack.py --settings "$env:USERPROFILE/.config/kb-suite" --output E:/ks-delivery
~~~

说明如下：

- `--settings` 指向实际在线部署的配置目录（目录下包含 `enterprise/releases/history.json`）。
- `--output` 必须位于代码仓库和配置目录之外，建议预留至少 20 GiB 可用空间。
- 若仅用于开发测试、源部署未启用全部内置知识库后端，可显式追加 `--allow-partial-backends`。
- 打包器会自动记录源部署的认证方式到 `images.json` 的 `default_auth_mode` 字段，记录已打包后端到 `backends` 字段，并随包附带联邦认证、模拟认证、`connections.example.json` 模板与 WeKnora 初始化脚本。
- 打包需要 Git。先用当前代码和托管广场完成 `kbsuite.sh up`，再用同一个配置目录打包。打包器会按发布记录重新核对本地构建指纹、企业镜像标签、广场前端补丁、适配器版本和 `desktop-https`，如提示 `Missing or stale` 请先重建并部署后再打包。归档根目录的 `images.json` 记录打包时间、Git 提交、构建指纹、认证方式默认值、后端清单与各服务镜像 ID。
- 可选参数 `--user-web-dist` / `--manager-web-dist` 用于逐文件核对同版静态资源与发布镜像，内容不一致时终止打包；镜像通过校验后仍会检查广场登录入口与预置同步能力。

打包完成后，输出目录会生成同一次构建的 **install.sh**、**workswarm-amd64.tar** 以及可选参考模板 **deploy.example.env**。将 **install.sh** 和 **workswarm-amd64.tar** 拷入内网即可运行；如果客户希望提前写好配置文件一键安装，可以一并拷贝 **deploy.example.env** 作为模板。`install.sh` 内嵌本次归档的 SHA-256 校验值，不能用仓库里的模板脚本替代，且运行不依赖 `deploy.example.env` 存在。离线包只包含镜像、运行脚本、配置模板和初始化 SQL，不包含工作区、数据库数据、开发机凭据或用户的 `connections.json`。

## 第三步：内网交互安装

内网目标机需要 Linux x86_64、本机 Docker Engine、支持 `--wait` 和 `!reset` 的 Docker Compose v2.24.4+ 或 v5、OpenSSL、Bash、GNU tar、sha256sum、flock 和 Python 3.11.4+（支持 `tarfile.data_filter`）。建议配置 8 核 CPU、16 GiB 内存，Docker 数据盘预留至少 45 GiB 可用空间。

将 `install.sh` 和 `workswarm-amd64.tar` 放在同一目录，在交互终端执行：

~~~bash
bash install.sh
~~~

首次安装时，脚本会按顺序提示确认以下参数（每项都有默认值，直接回车沿用默认值）：

1. **对外访问主机名或 IPv4（`KBS_PUBLIC_HOST`）**：默认 `127.0.0.1`。填写内网主机名或 IPv4 时，三个对外 Web 入口默认监听 `0.0.0.0`，也可提前用 `KBS_WEB_BIND` 指定监听地址。
2. **登录认证方式（`KBS_AUTH_MODE`）**：可选 `local`（原生认证）、`oauth2`（真实企业统一认证）或 `oauth2-demo`（模拟认证），默认与打包时的认证方式一致。内网远程访问请选择 `oauth2` 或 `local`；`oauth2-demo` 仅支持本机 `127.0.0.1` 回环访问。
3. **知识库后端（`KBS_KNOWLEDGE_BACKENDS`）**：默认启用离线包内的全部后端（如 `dap,weknora`），可按需删减为 `dap` 或 `weknora`。
4. **服务端口**：依次确认用户端（默认 `15199`）、管理台（默认 `15200`）、企业广场（默认 `9002`）；若选择 `oauth2-demo`，额外确认模拟 IdP 端口（默认 `15198`，不可设为 `8770`）。随后询问是否修改高级本机端口（知识网关 `5195`、LoopForest `5196`、DeepAnalyze `5197`），默认 `N` 直接回车沿用默认值，输入 `y` 后可逐项修改。
5. **真实企业统一认证配置（仅选择 `oauth2` 时出现）**：脚本会打印包内模板路径 `<安装目录>/runtime/kb-suite/deploy/compose/swarm/enterprise/federation/connections.example.json` 以及当前工作台回调地址。
   - 输入已有 `connections.json` 的文件或所在目录路径：脚本校验格式、同源地址和回调地址后，以 `0600` 权限复制到 `state/federation/connections.json`；校验不通过时显示具体原因，可修改后重试。
   - 直接回车留空：立即进入 `configure-login` 交互向导，按提示填写企业认证地址、应用标识、密钥和组织 ID，自动生成并校验 `state/federation/connections.json`。
6. **模型接口配置**：随后在启动准备阶段提示输入 `KBS_LLM_BASE_URL`、`KBS_LLM_API_KEY`、对话模型名和向量模型名。内网接入真实模型服务时直接填写；若暂时只验收登录和页面，一路回车即可使用占位配置启动。

默认启用内置桌面 HTTPS 网关（`desktop-https`），自动生成部署证书，桌面 HTTPS 与工作台 HTTP 共用 `KBS_USER_PORT`，无需额外开放端口。若显式设置，`ENTERPRISE_TLS_MODE` 仅支持 `auto`，`IDENTITY_DESKTOP_SERVER_ORIGIN` 应使用与工作台一致的主机和端口（HTTPS），`ENT_WEB_PORT`、`ENT_WEB_BIND` 应与 `KBS_USER_PORT`、`KBS_WEB_BIND` 一致。

也可在首次执行前通过环境变量预设部分参数：

| 变量 | 默认值或用途 |
| --- | --- |
| KS_INSTALL_DIR / KS_PROJECT | 安装脚本旁的 `workswarm` 目录 / `ks-offline` 项目前缀，须使用独立目录和未占用的前缀 |
| KBS_PUBLIC_HOST / KBS_WEB_BIND | 浏览器使用的主机名或 IPv4（如 `workswarm.example.org`）/ 监听 IPv4 |
| KBS_AUTH_MODE | `local`、`oauth2` 或 `oauth2-demo`（默认沿用打包时的认证方式） |
| KBS_KNOWLEDGE_BACKENDS | 已打包后端的子集，默认启用全部已打包后端（如 `dap,weknora`） |
| KBS_USER_PORT / KBS_MANAGER_PORT / KBS_SKILLHUB_PORT | 用户端 `15199` / 管理台 `15200` / 企业广场 `9002` |
| KBS_DEMO_IDP_PORT | `oauth2-demo` 模拟 IdP 端口，默认 `15198` |
| KBGW_PORT / LF_ENGINE_PORT / DA_ENGINE_PORT | 本机知识网关 `5195`、LoopForest `5196`、DeepAnalyze `5197` |
| KBS_LLM_BASE_URL / KBS_LLM_API_KEY | 客户的模型接口及密钥；非交互运行时通过受保护环境提供 |
| DA_KB_CHAT_MODEL / DA_KB_EMBED_MODEL | 客户模型服务对应的对话和向量模型标识 |
| KBS_START_TIMEOUT | 启动阶段超时秒数，离线默认 `1200` |

## 使用 `--config` 单文件无交互部署

在线 `./kbsuite.sh` 和离线 `install.sh` 共享同一套首次配置逻辑，并支持通过 `--config <配置文件>`（或环境变量 `KBS_DEPLOY_CONFIG`）一次性传入所有参数。参考模板位于仓库 `kb-suite/deploy/compose/deploy.example.env`（离线打包也会同步生成在输出目录及归档内）。

复制模板到仓库和安装目录之外，按需修改其中的主机名、认证方式、后端、端口与模型参数，然后直接执行：

~~~bash
# 离线单文件无交互安装
bash install.sh --config ~/my-deploy.env

# 在线单文件无交互部署
cd kb-suite/deploy/compose
./kbsuite.sh --config ~/my-deploy.env up
~~~

使用 `--config` 时的规则如下：

- **零交互直接执行**：脚本把 `--config` 视为用户已经确认好的完整配置，不再弹出任何交互问答。文件中已填写的项直接使用，未填写的常规项沿用默认值。
- **必填项校验**：如果填写了真实 `KBS_LLM_BASE_URL` 却未填写 `KBS_LLM_API_KEY`（或相反），或者选择了 `oauth2` 认证却既未提供 `KBS_CONNECTIONS_PATH` 又在 `state/federation/connections.json` 不存在，脚本会直接报错退出并指出缺少的配置项。如果模型地址和密钥都留空，脚本自动写入占位配置（`http://127.0.0.1:1/v1` 和 `login-only`），便于先启动验收登录和页面。
- **参数优先级**：命令行参数（`--auth`、`--authz`、`--backends`）优先于环境变量，环境变量优先于 `--config` 文件，最后是默认值。
- **敏感配置分文件保存**：非敏感参数写入 `state/deploy.env`；模型地址、`KBS_LLM_API_KEY` 与模型名以 `0600` 权限写入 `state/secrets.env`，不会写入 `deploy.env`；`KBS_CONNECTIONS_PATH` 指向的 `connections.json` 经校验后以 `0600` 权限复制到 `state/federation/connections.json`。
- **同机多实例**：需要在一台机器上运行多个独立实例时，通过环境变量分别指定 `KS_INSTALL_DIR` / `KS_PROJECT`（离线）或 `KBS_SECRETS_DIR` / `KBS_ENTERPRISE_PROJECT` / `KBS_PROJECT`（在线）。

## 使用手册更新

内置企业版启用 DA 知识管线和强制授权，并配置可用的对话与向量模型后，部署会为每个组织同步只读的「Knowledge Swarm使用手册」。

1. 在打包机更新[手册目录](../../service/kb-gateway/kb_gateway/manual/)中的 6 篇 Markdown 文档。保留原配置和数据卷，在 `kb-suite/deploy/compose/` 执行 `./kbsuite.sh up`，验证通过后按第二步重新打包。含 DA 的离线包会校验网关镜像内的手册与源文件是否一致。
2. **更换离线包时，即使只修改了手册，也要使用新版 `bash install.sh --upgrade`。** 保持原 `KS_INSTALL_DIR` 和 `KS_PROJECT` 不变。使用同一包重跑时执行 `bash install.sh`。
3. 安装器先核对镜像中的手册与打包清单。部署按内容摘要识别版本，已有同名库也会检查更新。新版通过解析、检索和原件校验后才切换。校验失败时保留上一版，无需删除知识库或数据卷。若提示创建结果未确认，请按[手册导入失败后如何恢复](../compose/swarm/enterprise/README.md#手册导入失败后如何恢复)核查回执后再重试。

如果适配器确认请求未发出，恢复连接后重跑升级即可。若看到 `Unconfirmed DA creation` 且安装器已自动回退，请先核查警告中的随机库名和 DA 创建结果。确认写入已经停止且决定放弃该次未发布的导入后，沿用原 `KS_INSTALL_DIR` 和 `KS_PROJECT`，执行 `KBS_MANUAL_ABANDON_PENDING='<随机库名>' bash install.sh --upgrade`。将占位符替换为警告中的完整名称。此参数只用于本次升级的新版网关，回退时不会传给旧版。

## 恢复、原地升级、重新配置与验收

保留安装目录下的 `runtime`、`state`、`.release` 和 Docker 数据卷。使用同一离线包、目录和项目前缀再次执行 `bash install.sh`（或在线再次执行 `./kbsuite.sh up`）时，默认沿用已有配置并打印摘要提示，用于恢复中断的初始化或重启服务，不会重复弹窗打扰。请勿删除 `state` 目录后复用旧数据卷。

### 原地升级（保留存量配置与数据）

升级前建议先备份配置目录（在线为 `$KBS_SECRETS_DIR`，离线为 `<安装目录>/state`）以及数据库卷，防止新版本执行不可逆的表结构变更后需要恢复旧数据。

- **在线原地升级**：在原仓库目录执行 `git pull` 拉取新代码，保持原配置目录与项目前缀不变，直接执行 `./kbsuite.sh up`。脚本自动比对各服务源码指纹并增量重建变化镜像，按组替换变更容器；若新版本健康检查失败，会自动回滚恢复上一版发布。
- **离线原地升级**：将新批次的 `install.sh` 和 `workswarm-amd64.tar` 放入新目录，保持原有 `KS_INSTALL_DIR` 与 `KS_PROJECT` 不变，显式追加 `--upgrade`：

~~~bash
# 使用默认安装目录与项目前缀时
KS_INSTALL_DIR=/path/to/existing/workswarm KS_PROJECT=ks-offline bash install.sh --upgrade
~~~

执行 `--upgrade` 时，脚本会校验归档 SHA-256 与项目前缀一致，导入新版镜像并暂存旧 `runtime` 为 `.runtime.prev`，随后沿用原 `state/` 配置和 Docker 数据卷，仅重建镜像或配置发生变化的容器；若升级或校验失败，脚本会自动切回原 `runtime` 目录并恢复上一版服务。升级过程同样遵守锁定项约束，新包须包含原实例已启用的全部知识库后端。

如果同一台主机上运行了多套实例，升级前可通过以下两种方式核对目标实例的 `KS_PROJECT` 与 `KS_INSTALL_DIR`：

~~~bash
# 方式 1：按管理台端口反查各实例的项目前缀（KS_PROJECT）与运行目录（去掉 /runtime/... 即为 KS_INSTALL_DIR）
docker ps -a \
  --filter "label=com.docker.compose.service=manager-web" \
  --format '项目前缀={{.Label "com.docker.compose.project"}}\t管理台端口={{.Ports}}\t运行目录={{.Label "com.docker.compose.project.working_dir"}}'

# 方式 2：已知安装目录时查看 .release（格式为 <归档SHA256>:<KS_PROJECT>）与 state/deploy.env
cat <安装目录>/.release
cat <安装目录>/state/deploy.env
~~~

### 原地重新配置

若需要在已部署目录上交互修改对外主机、端口、模型配置或 `oauth2` 的 `connections.json`，可显式追加 `--reconfigure`（支持与 `--config <文件>` 联用，也可与 `--upgrade` 同时使用）：

~~~bash
# 在线重新配置已有实例
./kbsuite.sh --reconfigure up

# 离线重新配置已有实例
bash install.sh --reconfigure
~~~

向导会把当前值显示为默认项，直接回车保持不变；与数据库绑定的锁定项（认证方式、知识权限开关、知识库后端）不允许原地切换，如需更换认证方式或重新选择后端，请改用新的配置目录和项目前缀部署。

使用 `docker compose -p 项目名 ps -a` 查看三个项目（原前缀、前缀`-kb`、前缀`-skills`）：

- 平台项目包含 11 个核心服务（含 `desktop-https`）；启用 `oauth2-demo` 时额外包含 `employee-idp`。
- 知识项目包含已启用后端对应的存储与适配器服务、3 个引擎服务以及 4 个授权服务。
- 企业广场项目包含 8 个服务（含退出码为 0 的一次性初始化任务 `hub-init`）。

安装完成后，脚本自动检查容器状态、工作台 HTTPS 证书与桌面公钥接口、插件目录、HTTP 入口与企业广场连接；选择 `oauth2` 时还会验证员工登录跳转地址。初始管理员凭据保存在 `state/enterprise/enterprise.env`；选择 `oauth2-demo` 时，模拟员工凭据位于 `state/enterprise/demo/`；选择 `oauth2` 时，员工通过企业统一认证登录，管理台仍使用 `enterprise.env` 中的管理员账号。
