# Modeling / Consumer 配套测试

答案字段契约需要 `agent-solution` 中配套 Consumer 代码。本仓保留的旧 `consumer/`
仍被其他历史测试使用，不能作为这三项新契约测试的执行端，也不能删掉相关源码检查。

## 提交与 CI 输入

合入前必须运行 `run-tests.sh cross-repo`（三项用例：两种数据访问模式的安装校验、
真实 Parser/Handler 执行），或者运行包含它们的 `backend` / `all`。
不能仅凭建模单仓测试通过放行，也不能在缺少 Consumer 时跳过这三项。

CI 的检出步骤需准备两个完整仓库，保留 Consumer 同级 plugins：

```text
<work>/knowledge-scaffold/
<work>/agent-solution/common/knowledge-scaffold/consumer/backend/
<work>/agent-solution/common/knowledge-scaffold/plugins/
```

消费侧配套提交形成后，将其 **40 位提交 SHA** 作为 CI 参数 `CONSUMER_TEST_REVISION`，
在独立 checkout 中检出该 SHA。不要使用浮动分支名，也不要用不含答案字段修改的旧 HEAD
作为配套版本。脚本不会自动 fetch、切分支或覆盖现有工作区。

```bash
# 在独立的 CI checkout 中执行；revision 由配套 PR 的实际提交提供。
git -C "$CONSUMER_CHECKOUT" checkout --detach "$CONSUMER_TEST_REVISION"
export CONSUMER_TEST_BACKEND="$CONSUMER_CHECKOUT/common/knowledge-scaffold/consumer/backend"
export PYTHON=/path/to/test-venv/bin/python
bash modeling/onto-modeling/deploy/run-tests.sh cross-repo
```

预检核对真实 Git HEAD、工作区是否干净、目录布局、答案字段契约及真实模块导入。
失败时在运行测试前退出 2。测试失败则退出非零。`frontend` 模式不依赖外部消费仓。
报告目录包含 `consumer-test-environment.json`（实际 SHA、解释器、安装依赖版本和预检结果）
及 `onto-modeling-cross-repo.xml`，需作为同一次 CI 运行的证据保留。

## 测试环境依赖

使用 Python 3.11+ 的独立测试环境，先按建模后端要求安装依赖和 pytest/httpx。
跨仓用例还需当前 Consumer 的数据连接、SQL 解析和运行时公共依赖。
**不要直接叠加两端完整 requirements**：两端 OpenJiuwen 版本不同，合并会产生冲突。
这些用例不会启动 OpenJiuwen 模型、真实数据连接或沙箱容器。

```bash
"$PYTHON" -m pip install -r modeling/onto-modeling/backend/requirements.txt pytest httpx
"$PYTHON" -m pip install -r modeling/onto-modeling/deploy/requirements-cross-repo.txt
```

`requirements-cross-repo.txt` 只维护该测试路径需要的消费依赖；配套 Consumer 升级时，
需对照其 requirements 更新并重跑跨仓任务。预检执行与测试一致的模块加载（包括插件），
缺少任何传递依赖时明确失败，不以模拟模块代替。实际安装版本写入报告。

## 本地未提交联调

本地可将当前消费 HEAD 设为 `CONSUMER_TEST_REVISION`，显式设置
`CONSUMER_TEST_ALLOW_DIRTY=1` 后运行相同任务。报告会记录 dirty 状态，并强制
`release_evidence=false`，即使工作区恰好干净也不能作为正式提交验收。
两侧提交准备好后，必须取消此开关，在干净配套 Consumer checkout 上重新运行。
