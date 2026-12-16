# 对话流式转发与并发回归报告

本报告仅使用离线构造的事件、临时工作区与回环连接。没有真实问答、线上流量或远程模型调用。结果用于验证收发语义和并行边界，不代表模型吞吐或整机容量。

| 验证项 | 条件与判定 | 结果 |
| --- | --- | --- |
| Python Web 代理 | 同时发起 30 个独立 POST，上游先写入各自标记；所有客户端都读到首帧才允许任一连接发结束帧 | 30/30 首帧正确，结束帧完整；普通 JSON 创建接口保留 201 和响应体 |
| 兼容镜像 | 单容器 0.2.8 重新构建后执行相同用例 | 30/30；Date、Server 响应头各一次 |
| 企业 Web 入口 | 使用企业模板生成实际配置，执行 nginx -t | 通过；已有重复 MIME 类型警告 |
| HTTP 与初始化 | HTTP 路由、终帧清理、批处理、构造等待及上述 Web 代理用例 | 86 项通过 |
| 工作区和技能 | 同时准备、取消隔离、索引批量更新与用户技能状态 | 64 项通过，时限用例说明见下文 |
| 网关 | 多会话队列饱和、快照、结束消息、单连接断开 | 14 项通过 |
| 前端 | 不同流交错、同字增量、快照覆盖、跨批刷新 | 8 项通过，TypeScript 检查和 Vite 生产构建通过 |
| 装配 | 配置、初始化脚本、归档基线与补丁台账 | 21 项通过 |

## 复现

在企业目录按 README 的固定归档和装配顺序应用补丁。以下命令使用已装配环境，前端测试在 frontend 目录执行。代理测试也可在下述兼容镜像中单独运行，测试目录从外部只读挂载。

~~~sh
python -m pytest -q tests/test_web_stream_proxy.py
python -m pytest -q tests/unit_tests/server/test_http_server.py tests/unit_tests/server/test_enterprise_http_stream_completion.py tests/unit_tests/server/test_sse_chat_deltas.py
python -m pytest -q tests/unit_tests/agentserver/test_deep_adapter_rail_build_timing.py tests/unit_tests/agentserver/test_enterprise_startup_io.py tests/unit_tests/agentserver/test_skill_manager_enterprise_state.py tests/unit_tests/agentserver/test_skill_manager_local_skills_dir_name.py tests/unit_tests/agentserver/test_skill_manager_enable_disable.py
python -m pytest -q tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py
npm run test:stream-delta-batcher
~~~

第一行在本仓企业部署目录运行；第二、三行在已装配的 Swarm 目录、第四行在 Gateway 目录运行。技能列表 100ms 用例在跨系统挂载上曾超时一次，单独重跑通过，保留原门槛。

## 上线复核

1. 确认实际入口与镜像。企业 Compose 重建 user-web 和 execution，更新 Gateway、AgentServer、Web Server；Lite 重新装配。保留原镜像、前端与版本清单以便同时回退。
2. 只使用单容器 0.2.8 时，在本目录执行 `docker build -f Dockerfile.compat-web -t kb-suite/swarm:stream-local .`，构建工具镜像需带 Git。显式设置 KBS_COMPAT_SWARM_IMAGE 后重建旧版服务，恢复原标签即可回退。该镜像只调整 Python Web 转发，不自动获得企业运行时和前端补丁。其他版本需核对基线，禁止强制套用。
3. 同一模型和固定合成题分别压测单路与多路，记录首响应头、首正文、整轮结束、超时及网关错误。并行记录各入口首次写入时间与上游连接状态。核验流式传输时，比较真实前端所用协议。
4. 对照 AgentServer 的 cold start、registry 和 chat timing 日志，分辨冷启动等待、创建时间、首次模型/工具事件与首段正文。首事件时间从流处理入口起算，包含前置步骤；不是模型服务端推理耗时。模型客户端和工具执行器需分别提供实际调用计时。
5. 出现 502 时核对上游连接、响应头、断连时刻和进程日志，禁止自动重放聊天 POST。仅在单机出现可重复的 CPU、内存、I/O 争用且分离后有改善时考虑拆机。
