# 五包联合部署手册（Docker Compose）

本手册对应 `deploy/install-consumer-modeling.sh` 的非交互式安装、升级和旧版 Auth 所有权迁移。交互式操作和各发布包的结构见[交互式部署与升级脚本说明](交互式部署与升级脚本说明.md)。CCE 使用独立的[联合部署手册](../modeling/deploy/cce/docs/joint-deployment.md)，不使用下文的五包 Compose 命令。

本仓 `consumer/` 是旧版代码；正式交付的 Consumer 与独立 Auth 发布包来自 Consumer 维护仓库。当前 `deploy/build.sh` 仍构建含内置 Auth 的旧整包，**其产物不能作为本安装器的 Consumer 包**。交付时分别取得五份发布包，并使用与发布包配套的联合安装脚本。

## 1. 服务和发布包

| 必填参数 | 发布包 | 安装后的目录 | 说明 |
| --- | --- | --- | --- |
| `--auth-package` | 独立 `onto-auth-*.tar.gz` | `<INSTALL_ROOT>/onto-auth`，或记录中的 Auth owner 目录 | 单独管理 Auth 账号和镜像 |
| `--consumer-package` | 不含 Auth 的 external 模式 `onto-agent-*.tar.gz` | `<INSTALL_ROOT>/onto-agent` | Backend、Frontend、MCP 等 Consumer 服务 |
| `--knowledge-hub-package` | `knowledge-hub-*.tar.gz` | `<INSTALL_ROOT>/knowledge-hub` | 知识包与资料 |
| `--onto-modeling-package` | `onto-modeling-*.tar.gz` | `<INSTALL_ROOT>/onto-modeling` | 建模项目与工作区 |
| `--evaluation-package` | `evaluation-*.tar.gz`，或完整包中的 `eval-service/` 目录 | `<INSTALL_ROOT>/eval-service` | 评测任务与记录 |

五项参数在首次安装、分离部署升级和旧版迁移升级时均必填。安装器先校验发布包，拒绝内置 Auth 的 Consumer 包；随后按 **Auth → Consumer → Hub → Onto Modeling → Evaluation** 的顺序安装或升级。已有独立 Auth 且目标镜像相同时跳过 Auth 镜像升级。安装器不会因某项服务已运行而允许省略对应发布包。

默认安装根目录为 `/opt/onto-agent-stack`；可以用 `INSTALL_ROOT` 更改。新环境默认在 `<INSTALL_ROOT>/onto-auth/.env` 创建权限为 `0600` 的独立 Auth 配置，生成管理令牌和初始管理员密码；部署日志不输出这些值。需要自定义 Auth 身份或密码策略时，在首次安装前准备好受保护的配置文件。已安装环境须保留原有 Auth owner、签发身份、账号数据和各服务的 `.env`。

目标机须为 Linux，具备运行中的 Docker Engine、Bash 3.2+、Python 3，以及 `curl`、`sha256sum`、`flock`、`tar`、`gzip` 等工具；完整依赖见[现场依赖](交互式部署与升级脚本说明.md#1-现场依赖)。默认宿主端口为 Consumer Backend 5055、MCP 7488、Frontend 8888、Onto Modeling 5100 和 Evaluation 5180。Auth 5056 与 Hub 8200 默认只在容器网络内访问。自定义端口和已有容器归属由安装器检查。

## 2. 首次安装与升级

以下路径是示例，运行前替换为实际五个发布包路径；发布包路径可为绝对路径或相对当前目录的路径。通配符必须唯一匹配。首次安装：

```bash
INSTALL_ROOT=/opt/onto-agent-stack bash deploy/install-consumer-modeling.sh \
  --consumer-package /path/to/consumer-release.tar.gz \
  --auth-package /path/to/onto-auth-release.tar.gz \
  --onto-modeling-package /path/to/onto-modeling-release.tar.gz \
  --knowledge-hub-package /path/to/knowledge-hub-release.tar.gz \
  --evaluation-package /path/to/evaluation-release.tar.gz
```

Auth 已由独立 owner 管理时，升级仍提供五份目标包：

```bash
INSTALL_ROOT=/opt/onto-agent-stack bash deploy/install-consumer-modeling.sh upgrade \
  --consumer-package /path/to/consumer-release.tar.gz \
  --auth-package /path/to/onto-auth-release.tar.gz \
  --onto-modeling-package /path/to/onto-modeling-release.tar.gz \
  --knowledge-hub-package /path/to/knowledge-hub-release.tar.gz \
  --evaluation-package /path/to/evaluation-release.tar.gz
```

Auth 仍由旧 Consumer 管理时，使用现有 Consumer 安装目录迁移所有权并升级，不能同时传入 `upgrade`：

```bash
bash deploy/install-consumer-modeling.sh \
  --upgrade-from /path/to/old-stack/onto-agent \
  --consumer-package /path/to/consumer-release.tar.gz \
  --auth-package /path/to/onto-auth-release.tar.gz \
  --onto-modeling-package /path/to/onto-modeling-release.tar.gz \
  --knowledge-hub-package /path/to/knowledge-hub-release.tar.gz \
  --evaluation-package /path/to/evaluation-release.tar.gz
```

未显式设置 `INSTALL_ROOT` 时，旧目录名为 `onto-agent` 则默认使用其父目录作为安装根目录。已有独立 owner 的升级会沿用 Consumer 接入记录中的 Auth owner 目录；不要按默认路径重建账号库。安装或升级中断时保留发布包、运行配置、owner 记录和安装器留下的备份，先检查实际状态，再按对应组件的恢复说明处理。Auth 的独立升级与回退使用其发布包内的 `deploy/auth-upgrade.sh`；Consumer 单组件操作使用其发布包工具。

也可运行 `bash deploy/install-consumer-modeling-interactive.sh` 选择首次安装或分离部署升级；旧 Auth 迁移使用 `bash deploy/upgrade-consumer-modeling-legacy-interactive.sh`。交互式入口最终调用同一联合安装器。

## 3. 安装后核验

安装器会检查独立 Auth owner、Consumer 与 Auth 的连接、Hub、Onto Modeling 和 Evaluation 的部署与就绪情况。完成后仍应按实际端口核验 Consumer、MCP、建模、评测页面及登录与跨服务业务请求：

```bash
curl -fsS http://127.0.0.1:5055/health
curl -fsS http://127.0.0.1:7488/health
curl -fsS http://127.0.0.1:8888/
curl -fsS http://127.0.0.1:5100/api/health
curl -fsS http://127.0.0.1:5180/evaluation/api/health
```

Auth 和 Hub 未默认发布宿主端口，应从所属容器网络或组件工具检查其健康状态。Consumer 可在安装目录运行 `deploy/opsctl status` 和 `deploy/opsctl verify`。旧 `deploy/deploy-stack.sh status` 只覆盖旧 Consumer Compose，不能作为五包联合部署的全栈验收。

## 4. 备份与恢复

五包安装涉及彼此关联的数据和配置。升级前或定期备份时，先确定所有数据实际挂载位置、停止相关写入，并把同一时间点的资料作为一组保存。**保留原有账号卷、签发身份、加密密钥和 Secret 引用**；不能仅凭新发布包重新生成这些内容。

| 组件 | 必须保留的内容 | 备份与恢复依据 |
| --- | --- | --- |
| Consumer | 运行时数据、`onto-agent/backend/.env`、Auth 接入记录及部署状态 | external 模式的 `deploy/backup.sh --confirm-writes-stopped` 只备份 Consumer runtime；按 Consumer 发布包的备份、恢复说明保存标准归档与配置 |
| 独立 Auth | 实际账号卷或挂载目录、`onto-auth/.env`、owner 状态与升级记录 | 从实际 Auth owner 记录和容器挂载确认数据位置；独立备份，恢复时沿用原账号卷和身份，不按空环境首装 |
| Hub | `knowledge-hub_knowledge-hub-data`、`knowledge-hub/.env` | [Hub 备份与恢复](../knowledge-hub/README.md#备份)；恢复需保留当前删除与授权元数据 |
| Onto Modeling | 实际 `onto-web-data` 卷、`onto-modeling/.env`、个人 Key 主密钥；使用连接器时还需保存插件卷与密钥卷 | [建模数据备份](../modeling/onto-modeling/README.md#数据备份)；默认应用备份位于数据卷内，应另存到卷外 |
| Evaluation | `knowledge-evaluation_evaluation-data`、`eval-service/deploy/.env` 或 `EVAL_ENV_FILE` 指向的文件 | [评测备份与恢复](../eval-service/README.md#恢复与清理)；`EVAL_ENCRYPTION_KEY` 与数据卷分开受控保管，恢复时必须使用原密钥 |

上表中 Auth 和建模卷的名称可能随 Compose 项目名变化；以 owner 记录、实际容器挂载与 `docker volume inspect` 为准。Consumer 存储也可能是宿主目录或 Docker 卷，不要仅按目录名推断。备份配置文件时保护权限，不要将令牌、密钥、账号数据或备份归档加入源码仓库。

恢复前停止写入并检查备份完整性，先恢复原 Auth 账号数据、owner 记录与配置，再恢复 Consumer 运行时及接入记录，随后恢复 Hub、Onto Modeling、Evaluation 的数据和各自运行配置。Hub 与 Evaluation 的恢复还须遵守其文档中的删除记录和元数据校验要求。启动后核验登录、项目、知识包和评测记录；如需重装组件，先恢复原数据与身份，再使用对应发布包工具，避免把旧卷当作空卷初始化。

目前联合安装器没有统一的跨五组件备份或恢复命令；上表是执行各组件备份和一致性恢复时的清单。
