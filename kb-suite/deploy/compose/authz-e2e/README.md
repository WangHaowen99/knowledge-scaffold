# 本机 WeKnora 权限联调

仅用于本机合成场景。此 Compose 启动独立的 auth-server、weknora-adapter 和 kb-gateway；复用已有 WeKnora 及权限服务。三个新服务分别限制为 96、192、192 MiB，只向回环地址发布端口。开始前用 `free -m` 和 `ss -ltn` 检查可用内存和端口；可用内存不足 600 MiB 不启动。默认网关模式为 `shadow`。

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

脚本经 REST 检查列表、八库详情和搜索，并调用 MCP `list_knowledge_bases`。输出仅保留逻辑库名、HTTP 状态、命中数量和同步状态。`shadow` 日志记录用户、动作、阶段和拟移除数量；`phase=scope` 表示搜索候选范围收窄。没有可索引文档时，使用该日志观察范围变化。

1. `legacy` 不带用户令牌；`shadow` 带令牌但仍返回三个空间的八库。两步都检查同步最近一轮已完成、有效比对数大于零、差异为零。
2. 切换前运行 `demo status`，并检查权限服务的自动关联和平台用户库权限。同步比对只覆盖外部主体，差异为零不能证明邮箱已关联。编辑私有 `e2e.env` 的 `KBGW_AUTHZ_MODE` 为 `enforce`，再运行 `e2e up -d --no-deps kb-gateway`、`demo enforce`。预期依据 `authz/model/tests/cases.md` 的基线表及 `all` 扩展规则；非预期结果返回非零。不能通过身份检查时不要长期切换到 `enforce`。
3. `demo status` 通过后，在本机合成环境运行 `permissions stop openfga`，接着 `demo outage`；无论结果如何，立即用 `permissions up -d --no-deps --no-recreate --no-build openfga` 恢复。故障中的比对可能报错；等待新一轮成功后再继续。`outage` 验证带令牌返回 503、无用户令牌正常，须在停机前单独检查同步状态。
4. 按 `kb-suite/service/weknora-adapter/tools/authz_fixture/README.md` 配置本机回环 `WEKNORA_BASE_URL`。运行 `demo status`，然后用 `seed.py --baseline` 切换，等待 `demo status` 显示切换后开始且成功完成的一轮，再运行 `demo enforce`。重复状态检查，用 `seed.py --share-all` 恢复，再等待新一轮并重试。只查看切换前遗留的状态不足以验证阶段变化。
5. 最后将 `KBGW_AUTHZ_MODE` 改回 `shadow`，执行 `e2e up -d --no-deps kb-gateway`，再运行 `demo shadow`。保留两套服务和数据卷；用 `docker stats --no-stream`、`free -m` 记录内存。

## 浏览器验收页

联调服务已运行后，可单独启动验收页。默认仅监听 `127.0.0.1:18103`；端口被占用时在私有 `e2e.env` 设置 `E2E_ACCEPTANCE_PORT`。验收页以内存上限 64 MiB、UID 1000 运行，只读挂载合成场景的 `weknora-fixture.json`。文件须由 UID 1000 持有且保持 `0600`；默认从私有配置目录读取，也可在私有 `e2e.env` 中设置 `E2E_ACCEPTANCE_FIXTURE`。测试账号密码、auth-server 连接器令牌、网关和适配器密钥只在服务端使用。该入口只用于本机合成验收；拥有端口访问权的人可选择任意预设测试账号。

```sh
e2e up -d --build --no-deps acceptance
```

在服务器本机浏览器访问 `http://127.0.0.1:18103/`。远程操作时，在本地通过 SSH 转发后访问 `http://127.0.0.1:<本地端口>/`（运行前替换占位符）：

```text
ssh -L <本地端口>:127.0.0.1:<端口> <用户>@<服务器>
```

页面将 WeKnora 各所属空间下的普通库、共享库和共享智能体可见库合并，对照 F、L、S 三个空间的八库。`shadow` 下平台应显示全部八库；`enforce` 下带用户令牌的列表应符合 `cases.md`，不带用户令牌仍显示全部八库。同步最近一轮失败或有差异时，先处理再验收。场景文件被替换后，从宿主机用 `e2e up -d --no-deps --force-recreate acceptance` 刷新挂载和阶段。

切换前按上文检查 `demo status` 和用户关联。修改私有配置的 `KBGW_AUTHZ_MODE` 后运行下列命令，使验收页和网关使用同一模式。结束后改回 `shadow` 并再次运行：

```sh
e2e up -d --no-deps kb-gateway
e2e up -d --no-deps acceptance
```
