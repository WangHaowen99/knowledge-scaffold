# 本机 WeKnora 权限联调

仅用于本机合成场景。此 Compose 启动独立的 auth-server、weknora-adapter 和 kb-gateway；复用已有 WeKnora 及权限服务。三个新服务分别限制为 96、192、192 MiB，只向回环地址发布端口。开始前用 `free -m` 和 `ss -ltn` 检查可用内存和端口；可用内存不足 600 MiB 不启动。默认网关模式为 `enforce`，和验收页要验证的行为一致；要观察 `shadow` 时在私有 `e2e.env` 里改 `KBGW_AUTHZ_MODE` 后重建 kb-gateway。

## 准备和启动

在仓库根目录运行下面的命令。将 `.env.example` 用作字段清单，在仓库外创建 `0600` 的 `e2e.env`，填入合成场景的私有配置，不要提交该文件。指定独立 auth-server 的 Docker 构建上下文、现有两个 Docker 网络、WeKnora API 地址和唯一的只读数据库主机名。为适配器入站、网关服务和测试 auth-server 分别生成密钥。快照写入和判定分别使用权限服务现有的 `AUTHZ_SOURCE_KEY` 和 `AUTHZ_ACCESS_KEY`。

为 F、L、S 合成工作空间分别准备一把 `full_access` 密钥。沿用 F 的 `WEKNORA_API_KEY`，缺少的 L、S 通道由合成空间 owner 通过 WeKnora API 创建 `authzfx-` 前缀密钥，分别存于 `WEKNORA_CHANNEL_L`、`WEKNORA_CHANNEL_S`。在 `WEKNORA_TENANT_KEYS` 中用私有场景文件中的空间 ID 替换 `.env.example` 的占位 ID；右侧保持环境变量名。建库默认落在 F（`WEKNORA_DEFAULT_TENANT`）。普通库列表应分别覆盖 F 的四库、L 的三库、S 的一库。详见 [WeKnora 适配器配置](../../../service/weknora-adapter/README.md)。

```sh
e2e_dir=kb-suite/deploy/compose/authz-e2e
private_dir="$HOME/.config/ks-authz"
e2e() { docker compose --env-file "$private_dir/e2e.env" -f "$e2e_dir/compose.yaml" "$@"; }
permissions() {
  docker compose -p ks-authz --env-file "$private_dir/authz.env" \
    --env-file "$private_dir/e2e.env" -f authz/deploy/compose.yaml "$@"
}
e2e config --quiet
e2e build
e2e up -d
```

使用独立数据卷初始化 auth-server，随机生成引导管理员密码和 `AUTHZ_CONNECTOR_TOKEN`。若此版本的 `/admin/users` 创建接口不接收邮箱，可用 `E2E_AUTH_REGISTRATION=true e2e up -d --no-deps auth-server` 临时开放注册，经 `/register` 创建 `u_chen`、`u_li`、`u_wang`、`u_qian`、`unlinked`。前四个邮箱用合成场景对应值，最后一个邮箱不与场景重合；随机密码保存到私有配置中。经带 `X-Admin-Token` 的 `/admin/users` 核对邮箱，再用 `e2e up -d --no-deps auth-server` 恢复关闭注册。不要使用已有 auth-server 的容器、用户或数据目录。

设置 `AUTHZ_AUTHSERVER_URL` 指向新 auth-server 在权限服务网络上的服务别名；权限服务使用 `AUTHZ_CONNECTOR_TOKEN` 读取用户。运行 `permissions up -d --no-deps --no-build authz`，仅重建权限服务。不要执行 `down`，不要重建数据库或 OpenFGA。

## 演示

使用有 `httpx` 的 Python 3.11 环境：

```sh
demo() { python "$e2e_dir/demo.py" "$1" --env-file "$private_dir/e2e.env" \
  --fixture "$private_dir/weknora-fixture.json"; }
demo legacy
demo shadow
e2e logs kb-gateway
```

脚本经 REST 检查列表、八库详情和搜索，并调用 MCP `list_knowledge_bases`。输出仅保留逻辑库名、HTTP 状态、命中数量和同步状态。`shadow` 日志记录用户、动作、阶段和拟移除数量；`phase=scope` 表示搜索候选范围缩小。没有可索引文档时，使用该日志观察范围变化。

1. `legacy` 不带用户令牌；`shadow` 带令牌但仍返回三个空间的八库。两步都检查同步最近一轮已完成、有效比对数大于零、差异为零。
2. 切换前运行 `demo status`，并检查权限服务的自动关联和平台用户库权限。同步比对只覆盖外部主体，差异为零不能证明邮箱已关联。编辑私有 `e2e.env` 的 `KBGW_AUTHZ_MODE` 为 `enforce`，再运行 `e2e up -d --no-deps kb-gateway`、`demo enforce`。预期依据 `authz/model/tests/cases.md` 的基线表及 `all` 扩展规则；非预期结果返回非零。不能通过身份检查时不要长期切换到 `enforce`。
3. `demo status` 通过后，在本机合成环境运行 `permissions stop openfga`，接着 `demo outage`；无论结果如何，立即用 `permissions up -d --no-deps --no-recreate --no-build openfga` 恢复。故障中的比对可能报错；等待新一轮成功后再继续。`outage` 验证带令牌返回 503、无用户令牌正常，须在停机前单独检查同步状态。
4. 按 `kb-suite/service/weknora-adapter/tools/authz_fixture/README.md` 配置本机回环 `WEKNORA_BASE_URL`。运行 `demo status`，然后用 `seed.py --baseline` 切换，等待 `demo status` 显示切换后开始且成功完成的一轮，再运行 `demo enforce`。重复状态检查，用 `seed.py --share-all` 恢复，再等待新一轮并重试。只查看切换前遗留的状态不足以验证阶段变化。
5. 最后将 `KBGW_AUTHZ_MODE` 改回 `enforce`，执行 `e2e up -d --no-deps kb-gateway`，再运行 `demo enforce`。保留两套服务和数据卷；用 `docker stats --no-stream`、`free -m` 记录内存。

## 浏览器验收页

联调服务已运行后，可单独启动通用权限验收页（`kb-suite/service/authz-console`）。默认仅监听 `127.0.0.1:18103`；端口被占用时在私有 `e2e.env` 设置 `E2E_ACCEPTANCE_PORT`。

启动前在私有 `e2e.env` 中补充以下字段（字段名见 `.env.example`）：

- `E2E_CONSOLE_GATEWAY_KEY`：给验收页用的 `kb-gateway` 服务密钥，具备 `manage,ingest,retrieve` 能力，用于读、检索和上传/删除测试。
- `AUTHZ_ADMIN_KEY`（可选）：未绑定来源的权限服务管理员密钥，填上后页面可查看最近 20 条访问记录。
- `E2E_PRESET_ACCOUNTS_FILE`（可选）：预设测试账号 JSON 文件路径（默认 `$HOME/.config/ks-authz/preset-accounts.json`，权限必须为 `0600`），格式为 `[{"username":"...","password":"...","label":"..."}]`。

```sh
e2e up -d --build --no-deps acceptance
```

在服务器本机浏览器访问 `http://127.0.0.1:18103/`。远程操作时，在本地通过 SSH 转发后访问 `http://127.0.0.1:<本地端口>/`（运行前替换占位符）：

```text
ssh -L <本地端口>:127.0.0.1:<端口> <用户>@<服务器>
```

验收页会自动从 `kb-gateway` 的 `/healthz` 读取当前模式，显示权限服务状态与同步自检摘要，并支持切换预设账号、手工登录或切换为“不带用户令牌”。按后端查看知识库和 6 项权限判定矩阵，或对单个库做读、检索和“上传测试文档再删除”测试。

切换模式时，修改私有 `e2e.env` 的 `KBGW_AUTHZ_MODE` 后只需重建 `kb-gateway`，然后刷新页面即可看到新模式：

```sh
e2e up -d --no-deps kb-gateway
```

## 权限控制面

需要通过界面管理 WeKnora 工作空间成员、知识库共享、账号关联或排查权限来源时，可按需启动权限控制面（`kb-suite/service/authz-admin`，服务名 `admin-console`，profile 为 `admin`）。默认仅监听 `127.0.0.1:18104`，端口冲突时在私有 `e2e.env` 中设置 `E2E_ADMIN_PORT`。

启动前在私有 `e2e.env` 中补充以下字段（字段名见 `.env.example`）：

- `WEKNORA_AUTHZ_ADMIN_KEY`：控制面调用 `weknora-adapter` 管理接口用的独立密钥，不能与 `WEKNORA_ADAPTER_KEY` 相同。
- `WEKNORA_ADMIN_TENANT_KEYS` 与各空间对应的 `WEKNORA_ADMIN_*`：`weknora-adapter` 向 WeKnora 发起成员和库共享写操作所用的各空间管理密钥。
- `AUTHZ_ADMIN_KEY`：未绑定来源的权限服务管理员密钥，用于推导路径、访问者查询、账号关联、日志查询和写入操作审计。

先确保 `weknora-adapter` 已加载上述变量，再启动控制面：

```sh
e2e up -d --no-deps weknora-adapter
e2e --profile admin up -d --build --no-deps admin-console
```

打开 `http://127.0.0.1:18104/`（远程使用 `ssh -L 18104:127.0.0.1:18104 <用户>@<服务器>` 转发），使用 `auth-server` 的引导管理员账号（用户名 `admin`，密码为 `E2E_AUTH_BOOTSTRAP_PASSWORD`）登录。普通用户（`role != admin`）会被拒绝。


## Swarm 入口

用 Swarm 工作台作为入口，从登录到权限判定整个过程验证一遍：浏览器经 edge 登录（kb-auth 把账号密码交给本联调环境的 auth-server 校验），Swarm 替登录用户签委托令牌，知识库插件、MCP 连接器和 DA 带着委托令牌调 kb-gateway，网关把令牌里的用户交给权限服务判定。叠加文件 `compose.swarm.yaml` 加入 kb-auth、开发版 Swarm、edge，profile `da` 另加 DA 引擎和它的 Redis；kb-gateway 打开委托令牌校验（`KBGW_TRUST_MODE=required`），并增加 `plugin`、`mcp`、`da` 三把密钥。

准备：

- 镜像：在 `kb-suite/deploy/compose` 下运行 `./kbsuite.sh build-swarm-dev`（同时把插件页面放进 `KB_PLUGINS_SRC`）；要验 DA 时再运行 `./kbsuite.sh build-da`。内存小的机器用 `DA_BUILD_MEMORY`、`DA_MAVEN_OPTS` 调低构建内存。
- 在仓库外再建两个 `0600` 的私有文件：
  - `swarm.env`：`KBS_PLUGIN_KEY`、`KBS_MCP_KEY`、`KBS_DA_KEY`、`DA_ENGINE_SECRET`（各自随机生成），`E2E_PLUGINS_DIR`（上一步的 `KB_PLUGINS_SRC`）。
  - `llm.env`：OpenAI 兼容的模型网关 `KBS_LLM_BASE_URL`、`KBS_LLM_API_KEY`。模型名用 `E2E_SWARM_MODEL`、`E2E_DA_MODEL` 指定。

```sh
swarm_e2e() {
  docker compose --env-file "$private_dir/e2e.env" --env-file "$private_dir/swarm.env" \
    --env-file "$private_dir/llm.env" -f "$e2e_dir/compose.yaml" -f "$e2e_dir/compose.swarm.yaml" "$@"
}
swarm_e2e config --quiet
swarm_e2e up -d --build kb-gateway kb-auth
swarm_e2e up -d swarm edge
swarm_e2e --profile da up -d kbs-redis da-engine   # 可选
```

浏览器打开 `http://127.0.0.1:18105/`（`E2E_EDGE_PORT`），用 auth-server 里的测试账号登录（`u_chen`、`u_li` 等，密码同验收页）。各服务的内存上限：kb-auth 96 MiB、Swarm 1200 MiB（`E2E_SWARM_MEM`）、edge 64 MiB、DA 900 MiB（`E2E_DA_MEM`，堆 `E2E_DA_JAVA_OPTS`）。

验证要点：

1. 知识库页：不同账号看到的库与 WeKnora 中的成员和共享一致；无权限的库打不开；只读账号上传被拒绝。
2. 主对话里用「知识库问答」专家（MCP 连接器）提问：只检索到当前账号有权限的库。
3. 任务中选择 DeepAnalyze：DA 的工具调用按会话绑定的用户判定。
4. 在权限控制面的访问记录里，这些请求带 `trace`（Swarm 追踪编号）和 `participant`（`plugin:kb-manager`、`mcp:kb-service`、`agent:deepanalyze` 等），点追踪编号可以筛出同一次提问的全部判定。

只停 Swarm 入口时运行 `swarm_e2e stop swarm edge kb-auth da-engine kbs-redis`；kb-gateway 要回到不带委托令牌的配置时，用不带叠加文件的 `e2e up -d --no-deps kb-gateway` 重建。
