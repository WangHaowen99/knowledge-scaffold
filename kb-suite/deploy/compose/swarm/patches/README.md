# JiuwenSwarm 可信层补丁

`build-swarm-dev` 构建开发版 Swarm 镜像时，按文件名顺序把这里的补丁打到源码上（`Dockerfile.dev`）。补丁实现 `contracts/swarm-trust/v1` 里 Swarm 一侧的部分；上游实现以后删掉补丁，参与者不用改。

| 补丁 | 内容 |
|---|---|
| `0001-trust-core.patch` | 新模块 `jiuwenswarm/trust/`：配置、Ed25519 签名、用户与参与者、用量和审计（SQLite）、入口检查、`/trust/v1/*` 路由、进程内挂钩；单测 `tests/unit_tests/trust/` |
| `0002-trust-hooks.patch` | 在 Swarm 原有代码里接入：Web 入口（`app_web.py` 的请求解析）、主 agent 的连接器配置（`interface_deep.py`）、团队模型池（`team_manager.py`）、外部成员的环境变量（`config_loader.py`）、会话归属检查（`execution_requests.py`） |

改动尽量放在新模块里，原有文件每处只加几行调用，所以跟上游同步时冲突少。`JIUWENSWARM_TRUST_MODE` 不是 `on` 时每个挂钩都原样返回。

## 基线

`BASE` 是补丁所基于的 jiuwenswarm 提交。`kbsuite.sh build-swarm-dev` 在没设 `SWARM_REF` 时用它；设了别的提交而补丁打不上，构建直接失败并提示基线。

## 改补丁

```bash
# 在 jiuwenswarm 的一个工作区里，从基线拉分支，按顺序打上现有补丁
git switch -c kb-suite/trust-patches "$(cat BASE)"
git am --keep-cr <kb-suite>/deploy/compose/swarm/patches/*.patch
# 修改、提交后重新导出（提交人改成占位，不留个人信息）
git format-patch --no-signature --zero-commit "$(cat BASE)"..HEAD -o <新目录>
```

导出后把文件改名为 `000N-<主题>.patch`，把 `From:` 一行换成 `kb-suite <kb-suite@example.com>`，再替换这里的文件。升级基线时先在新提交上 `git am`，解决冲突后同样导出，并更新 `BASE`。

补丁带的单测不进镜像。在打过补丁的 jiuwenswarm 源码根目录运行 `python -m pytest -q -p no:cacheprovider --noconftest tests/unit_tests/trust`：装好 jiuwenswarm 全部依赖时全跑；只装了 `httpx`、`cryptography`、`pyyaml` 也能跑，依赖完整 Swarm 的会话归属用例会跳过。

## 没有覆盖的

- 单 agent 模式下外部 harness 仍继承 Swarm 进程的环境变量（openjiuwen 合并 `os.environ`），模型密钥要在 openjiuwen 侧收紧。
- 团队成员的连接器走 openjiuwen 的团队装配，不经过主 agent 的连接器配置，还没有改走代理入口。
- 设置、连接器、自定义 agent 等全局配置仍然谁都能改；按角色限制要在网关的请求分发处做。
- 企业版（dev-stable）没有这些补丁，内核分叉的问题补丁解决不了。
