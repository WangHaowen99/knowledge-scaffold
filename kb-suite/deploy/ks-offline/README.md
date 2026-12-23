# WorkSwarm 企业版离线安装（Linux x86_64）

## 在 Docker Desktop 上打包

切换到 Linux 容器。在当前仓库先用一键部署完成一次企业版安装（本地认证、知识权限开启、DAP、托管企业广场），确认运行的版本就是要交付的版本。打包机依赖 Python 3.11.4+、Docker CLI 和相应镜像缓存。可停止服务但要保留 SkillHub 容器。打包取已成功发布的镜像，未构建的本地前后端修改不会自动进入镜像。若需更新镜像，先完成在线部署再导出。

从仓库根目录运行（PowerShell）：

~~~powershell
python -B kb-suite/deploy/ks-offline/pack.py --settings "$env:USERPROFILE/.config/kb-suite" --output E:/ks-delivery
~~~

Git Bash / Linux 也可在本目录执行：

~~~bash
bash pack.sh --settings ~/.config/kb-suite --output ~/ks-delivery
~~~

将 settings 指向实际的一键部署配置目录（其下有 enterprise/releases/history.json）。输出目录应位于源码和安装配置目录之外，建议预留至少 15 GiB，Docker 数据盘也要能存放导出的临时镜像层。

打包需要 Git。先用当前代码和托管广场完成 `kbsuite.sh up`，再用同一个配置目录打包。打包器按发布记录中的上游版本重新计算本地构建指纹，并检查企业镜像标签、广场前端补丁、适配器版本和 `desktop-https`。如提示 `Missing or stale`，请重建列出的镜像、成功部署后重新导出。归档根目录的 `images.json` 记录打包时间、Git 提交、工作区是否有改动、发布版本、构建指纹和各服务镜像 ID。

可选参数只用于逐文件核对同版静态资源与发布镜像，内容不一致时终止打包。镜像通过校验后仍会检查登录入口和预置同步能力。

~~~text
--user-web-dist E:/build/user-web/dist --manager-web-dist E:/build/manager-web/dist
~~~

只传入静态构建目录，不要传整个前端项目。两个目录都应有 index.html 和 assets/。若已有最新发布镜像，无需指定。

交付同一次导出的 **install.sh** 和 **workswarm-amd64.tar**。脚本内嵌本次归档的 SHA-256，不能用源码中的模板替代生成的安装脚本。归档包含镜像、DA 工具定义、企业广场初始化 SQL、启动配置及验证脚本，不迁移工作区、数据库数据、广场投稿和开发机凭据。随包提供的是服务镜像，语言模型及向量模型需使用客户网络可达的兼容服务。

## 在客户机上安装

准备 Linux x86_64、本机 Docker Engine、支持 --wait 和 !reset 的 Docker Compose v2.24.4+ 或 v5、OpenSSL、Bash、GNU tar、sha256sum 和 Python 3.11.4+（需有 tarfile.data_filter）。建议 8 核、16 GiB 内存、Docker 数据盘至少 40 GiB 可用。两份交付文件放在同一目录，执行：

~~~bash
bash install.sh
~~~

按提示输入浏览器实际访问的服务器 IPv4 或主机名（不带协议和端口），以及模型地址和密钥。主机名默认 127.0.0.1，只供本机访问；指定内网主机名或 IP 时三个 Web 入口默认监听所有网卡，可用 KBS_WEB_BIND 指定监听 IPv4。用户端、管理台和广场请统一使用填写的主机名，避免 SSO 来源不一致。HTTP 模式限受信内网。

默认启用内置 HTTPS 网关，自动生成部署证书，桌面 HTTPS 和工作台 HTTP 共用 `KBS_USER_PORT`，无需额外开放端口。首次安装无须设置桌面参数。若显式设置，`ENTERPRISE_TLS_MODE` 仅支持 `auto`，`IDENTITY_DESKTOP_SERVER_ORIGIN` 应使用与工作台一致的主机和端口（HTTPS），`ENT_WEB_PORT`、`ENT_WEB_BIND` 应与工作台端口和监听地址一致。

需要自定义时，在首次执行前设置以下环境变量：

| 变量 | 默认值或用途 |
| --- | --- |
| KS_INSTALL_DIR / KS_PROJECT | 安装脚本旁的 workswarm 目录 / ks-offline 项目前缀，须使用独立目录和未占用的项目前缀 |
| KBS_PUBLIC_HOST | 浏览器使用的服务器名，如 workswarm.example.org |
| KBS_USER_PORT / KBS_MANAGER_PORT / KBS_SKILLHUB_PORT | 用户端 15199 / 管理台 15200 / 企业广场 9002 |
| KBGW_PORT / LF_ENGINE_PORT / DA_ENGINE_PORT | 本机知识网关 5195、LoopForest 5196、DeepAnalyze 5197 |
| KBS_LLM_BASE_URL / KBS_LLM_API_KEY | 客户的模型接口及密钥；非交互运行时通过受保护环境提供 |
| DA_KB_CHAT_MODEL / DA_KB_EMBED_MODEL | 客户模型服务对应的对话和向量模型标识 |
| KBS_START_TIMEOUT | 启动阶段超时秒数，离线默认 1200 |

脚本校验归档、流式加载镜像、创建专用配置，在三个 Compose 项目中启动 11 个平台服务（含 desktop-https）、11 个知识及引擎服务和 8 个企业广场服务（含一次性 hub-init）。会另外执行授权库迁移和两个用户卷的 kb-manager 初始化。安装成功时输出入口地址；初始账号 admin、user1 的凭据由目标机生成，保存在安装目录的 state/enterprise/enterprise.env，请妥善保护并在首次登录后修改。

## 恢复与验收

保留安装目录的 runtime、state、.release 和 Docker 数据卷。相同介质、目录、项目前缀再次执行 bash install.sh 会沿用原安装，检查镜像，恢复中断的初始化或启动停止的服务。不要删掉配置目录后复用旧卷。该入口不做跨版本升级或历史数据迁移。使用 docker compose -p 项目名 ps -a 查看三个项目（原前缀、前缀-kb、前缀-skills）。

验收时检查 hub-init 退出码为 0，其余 29 个服务运行。安装器检查工作台端口的 HTTPS 证书、桌面公钥接口、HTTP 入口与两个持久卷中的知识库插件。用普通用户登录，验证知识库的个人解析设置、引擎配置和企业广场登录身份。接入模型后再验证对话、知识入库和检索。
