# 接入企业私有技能广场

内置企业版首次部署默认包含私有 SkillHub。已有独立 SkillHub 时，请在新装前将 `KBS_PRIVATE_SKILLHUB=off` 写入 `$KBS_SECRETS_DIR/deploy.env`，按方式二接入原站点。外部部署包和启用知识权限的外部管理面也请使用方式二。

## 方式一：内置企业版托管

在 `kb-suite/deploy/compose` 运行以下命令即可完成首次部署，前置条件见[企业部署说明](../README.md)。

```bash
./kbsuite.sh
```

- **全新安装**：自动创建独立的 `<企业项目名>-skills` 项目，初始化 MySQL、Redis、对象存储、凭据和内部 HTTPS，启动发布适配器、目录、网关和只读站点。只有站点端口对宿主机回环地址开放。可用 `./kbsuite.sh plan` 预览，不写入设置。
- **知识库入口**：每次启动内置企业版时，会把镜像中的 `kb-manager` 插件同步到 `web-server` 和 `gateway` 的持久 profile 并重启执行服务；内容与镜像一致时不做任何变更。
- **已有安装**：升级和中断续装沿用记录的开关和端口。旧环境如需新增托管广场，可在 `deploy.env` 设置 `KBS_PRIVATE_SKILLHUB=on` 后运行 `./kbsuite.sh`；尚无版本记录时请先用原配置和原版本建立部署基线。已有手工站点的数据不会自动迁移，勿复用其项目名、卷或端口。
- **端口与缓存**：默认站点为 `http://127.0.0.1:9002`。可设置 `KBS_SKILLHUB_PORT`（1024–65535，选择空闲端口）。首次下载 openJiuwen-ai/skillhub 固定版本 `0d1034c6b5bc9cd61cbd613848a646223d54f802`，校验 SHA-256 后缓存在 `$KBS_SECRETS_DIR/enterprise/skillhub`。可用 `KBS_SKILLHUB_ARCHIVE` 指向同一版本的 GitHub 源码 tar.gz。即便使用现成镜像，也需要该源码中的数据库初始化文件。
- **镜像**：缺少前后端镜像时按上游 Dockerfile 构建，需要访问镜像和依赖源。可用 `KBS_SKILLHUB_BACKEND_IMAGE`、`KBS_SKILLHUB_FRONTEND_IMAGE` 选择已加载的同版镜像，`KBS_SKILLHUB_STORAGE_IMAGE` 指定兼容的 SeaweedFS 镜像。上述变量可持久化在仓库外的 `$KBS_SECRETS_DIR/deploy.env` 中，命令行环境变量优先。使用定制镜像请保留这些配置。

### 管理员配置与验收

1. 使用脚本输出的 `http://127.0.0.1:<管理台端口>` 登录管理台。发布时校验来源，请保持地址一致。打开 **Agent资源 → 技能 → 企业技能广场 → 新增插件或技能**，选择 ZIP，点击 **预检资源包 → 确认发布**。这是管理员直接发布，不产生审批单。列表每行的 **下线** 调用 SkillHub 原生的删除版本接口：该版本从检索和安装中移除，资源包一并删除，不能恢复；最后一个版本下线后资源也随之删除。需要重新上架时再次发布。上游没有可恢复的停用或启用状态。
2. 内置首装会自动完成这一步：创建 `source_id=corp-skills` 的 `swarmskillhub` 技能源（显示名称“企业技能广场”，`endpoint_ref` 和 `allowed_hosts` 为 `skills.example.org`，保留 `search`、`check_updates`、`get_artifact`），并在默认助手模板“WorkSwarm 通用助手”的 **可选能力配置 → 技能源** 中引用它。该域名是托管网络内的服务别名，由执行端访问；浏览器使用上面的本地站点地址。升级、回滚或重跑 `./kbsuite.sh` 时也会核对一次，已有同名技能源直接复用，只追加缺失的引用，不覆盖管理员的修改。成功后在 `$KBS_SECRETS_DIR/enterprise/skill-source.ready` 留下标记；之后不再写入，管理员可在 **Agent资源 → 技能 → 技能源** 自行修改或解除引用。安装后管理员密码已被改过而无法自动配置时，标记内容为 `manual`，需按上一版本说明手动新建并引用。
3. 确认对应实例已授权给普通用户（首装已授权 `admin`、`user1` 和 WorkSwarm 组）。用户切换到该助手，打开 **技能 → 技能广场**，验证企业技能检索、安装和 **企业插件** 链接。切换至未绑定助手时不应显示该入口。脚本不分配其他用户或组的权限，也不自动安装技能。

### 停启与回退

用 `./kbsuite.sh status` 查看服务状态，`./kbsuite.sh logs hub-backend` 查看广场后端日志。

`./kbsuite.sh stop` 停止整套服务并保留数据；`./kbsuite.sh restart hub-backend` 仅重启已启用的广场后端。要停用广场，先取消助手模板对托管源的引用，并同步调整 `deploy.env` 中的显式开关，再执行 `KBS_PRIVATE_SKILLHUB=off ./kbsuite.sh up`。恢复时用原配置目录与项目名重新开启。备份需包含部署配置和配套数据卷，尤其是数据库、对象、密钥及其加密配置。

`./kbsuite.sh rollback` 使用目标企业版本记录的开关和端口，不回滚独立广场源码、镜像、数据库、已发布内容或管理台中的模板授权。

## 方式二：接入已独立部署的 SkillHub

先独立部署与上述版本兼容的 SkillHub，完成数据库初始化、对象存储、检索和只读站点部署。此方式只部署管理适配器，不创建或迁移数据库。

1. 按[企业部署说明](../README.md)重建管理台、执行端和用户端。运行用户端构建前设置 `VITE_ENTERPRISE_SKILL_SOURCE_ID=corp-skills` 和 `VITE_ENTERPRISE_PLUGIN_GALLERY=https://skills.example.org/?type=agent-plugin`。只使用可信的企业 HTTPS 地址，不在 URL 中携带凭据。修改后重新构建 user-web；未配置插件链接时仍能浏览已绑定技能源。
2. 配置下表变量，在企业部署命令的最后一个 Compose 文件之后追加 `-f "$ENTERPRISE_MARKET_DIR/compose.yaml"`，先执行 `config --quiet`，再执行 `up -d enterprise-market manager-web`。原生管理镜像仅应用管理台 0003；启用知识权限时使用 `prepare_manager.py` 的完整序列。管理适配器使用单进程、单副本，重启后需重新预检。不要为它映射宿主机端口。
3. 平台管理员进入 **Agent资源 → 技能 → 企业技能广场**，点击 **新增插件或技能**，选择不超过 32 MB 的 ZIP（包含 SKILL.md 或插件 manifest.json），点击 **预检资源包**，核对名称、类型和版本，再点击 **确认发布**。查看列表中的发布状态；更新请提高版本。这里只列出最近 200 条公开的技能与插件版本。管理员发布使用私有 Hub 的系统发布通道，不产生 WorkSwarm 审批中心工单；本地上传也不会自动发布。
4. 在 **Agent资源 → 技能 → 技能源** 新建并启用 `swarmskillhub` 源。填写与构建一致的 source_id、显示名称“企业技能广场”、endpoint_ref（如 `https://skills.example.org`）及实际下载域名 allowed_hosts。保留 search、get_artifact 和 check_updates 能力。为执行端配置下载域名白名单及可信证书，确保返回的制品地址可以访问。登录、发布目标与目录是独立配置，参见[发布与内部技能源](../README.md#企业版-skill-发布与内部技能源)。
5. 在 **Agent模板 → 编辑 → 可选能力配置 → 技能源** 引用该源，将对应的 Agent 实例授权给用户。用户切换到该实例，在 **技能 → 技能广场** 查看企业目录、搜索并按需安装技能，点击 **企业插件** 打开插件站点。无需先发起聊天。切换到未绑定该源的实例，确认入口消失。该配置不自动安装，也不代替预置技能分配。

| 变量 | 含义 |
| --- | --- |
| `ENTERPRISE_MARKET_DIR` | 本目录的绝对路径 |
| `ENTERPRISE_MARKET_IMAGE` | 与私有 Hub 同版且可直接导入 main、plugins_market 的 marketplace Python 镜像，包含 uvicorn、httpx 和 multipart 依赖 |
| `ENTERPRISE_MARKET_ENV` | 仓库外受保护的环境文件，使用同一私有 Hub 的数据库、对象存储、检索等配置。由部署系统注入，不依赖原镜像启动脚本生成凭据 |
| `ENTERPRISE_MANAGER_ORIGIN` | 浏览器访问管理台的完整来源，例如 `https://manager.example.org`，不含路径 |
| `ENTERPRISE_MANAGER_URL` | 适配器可达的可信 Manager 根地址，不含 /api。使用受信任证书或隔离的服务网络 |

## 权限边界与回退

管理台通过同源代理提交，适配器每次请求向 Manager 复核登录身份与平台管理员权限。预检结果与操作者、文件名和文件内容绑定。不要将适配器接入公共 Hub，也不要从用户端直连管理接口。企业技能源只控制助手内的展示和检索；可直接访问的站点和制品 URL 不自动继承 Agent 权限。需要限制直接访问时，在站点及下载入口另配企业认证或网络隔离，只向用户提供只读接口。

独立接入方式回退时先取消模板引用，移除附加 Compose 文件并按原部署重建 manager-web，停止独立适配器。原有私有 Hub 数据保留。执行端与用户端可一起切回原镜像。

## 回归

在隔离的 marketplace Python 环境提供上述 Manager 配置和合成数据库配置，从本目录执行 `python -B -m unittest -v test_enterprise_market`。测试使用真实 ZIP 解析和模拟的身份响应、发布写入。执行端测试见 `../tests/test_enterprise_skill_sources.py`，需在已应用补丁的执行镜像内运行。上线前使用独立测试库和合成账号复核发布、下载及直接访问策略。
