# 接入企业私有技能广场

适用于原生企业 Compose 和启用知识权限的管理面。默认不挂载管理入口。需先独立部署 SkillHub（对接版本 openJiuwen-ai/skillhub `0d1034c6b5bc9cd61cbd613848a646223d54f802`），完成数据库初始化、对象存储、检索和只读站点部署。此目录提供管理适配器，不创建或迁移数据库。建议先在隔离环境验证与现有 Hub 的兼容性。

## 接入步骤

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

回退时先取消模板引用，移除附加 Compose 文件并按原部署重建 manager-web，停止独立适配器。原有私有 Hub 数据保留。执行端与用户端可一起切回原镜像。

## 回归

在隔离的 marketplace Python 环境提供上述 Manager 配置和合成数据库配置，从本目录执行 `python -B -m unittest -v test_enterprise_market`。测试使用真实 ZIP 解析和模拟的身份响应、发布写入。执行端测试见 `../tests/test_enterprise_skill_sources.py`，需在已应用补丁的执行镜像内运行。上线前使用独立测试库和合成账号复核发布、下载及直接访问策略。
