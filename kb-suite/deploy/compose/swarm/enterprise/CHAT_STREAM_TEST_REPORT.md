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

## 单机双实例对照（2026-12-17）

在无外网的临时容器中运行真实 AgentServer 与 Gateway 的 WebSocket 客户端。运行时用独立测试配置，未启动企业身份服务、浏览器链路或外部引擎。固定回环模型等待 250 ms 后分段返回每路唯一标记，分段间隔 40 ms。按批次并发发送 20 个合成用户的请求，全部结束后在原会话追问。检查请求标识、增量拼接、最终正文和完成帧。每档 3 批，取每批第 19 个（共 20 个）耗时的中位数，单位为秒。

| 最终入口 | 首问首字 P95 | 首问完成 P95 | 追问首字 P95 | 追问完成 P95 | 正确请求 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 默认单实例 | 53.941 | 55.602 | 23.595 | 34.481 | 120/120 |
| 双进程按 Web 用户自动分配（8/12） | 44.200 | 46.845 | 25.458 | 34.377 | 120/120 |

首问首字等待减少约 18%，追问首字慢约 8%，追问完成时间基本持平。三批首问首字 P95 分别为单实例 54.193、53.941、53.506 和双实例 50.283、44.200、41.728。各批初始缓存和后台探测存在差异；适合集中新建对话时试用，保留单实例默认值。此前独立工作区手工均分的 240 次对话也都正确，未并入此表。

追加回归：AgentServer 与 HTTP 150 项、网关 17 项、30 路流式代理 1 项、前端 8 项、部署与脚本 93 项通过。覆盖实际 Worker 首事件记录、追问与中断的归属选择、连接异常不重放、双端配置不一致拒绝启动。实际 Compose 分别渲染两种配置，仅变更实例数时计划替换 agentserver 与 gateway。没有对现有服务执行覆盖升级，未验证远程模型、企业身份链路、真实中断或外部工具回调。

## 复现

在企业目录按 README 的固定归档和装配顺序应用补丁。以下命令使用已装配环境，前端测试在 frontend 目录执行。代理测试也可在下述兼容镜像中单独运行，测试目录从外部只读挂载。

~~~sh
python -m pytest -q tests/test_web_stream_proxy.py
python -m pytest -q tests/unit_tests/server/test_http_server.py tests/unit_tests/server/test_enterprise_http_stream_completion.py tests/unit_tests/server/test_sse_chat_deltas.py
python -m pytest -q tests/unit_tests/agentserver/test_deep_adapter_rail_build_timing.py tests/unit_tests/agentserver/test_enterprise_startup_io.py tests/unit_tests/agentserver/test_skill_manager_enterprise_state.py tests/unit_tests/agentserver/test_skill_manager_local_skills_dir_name.py tests/unit_tests/agentserver/test_skill_manager_enable_disable.py
python -m pytest -q tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py
npm run test:stream-delta-batcher
python -m pytest -q tests/unit_tests/server/test_chat_observation.py
python -m pytest -q tests/unit_tests/channel/test_local_agent_pair.py
~~~

第一行在本仓企业部署目录运行；第二、三、六行在已装配的 Swarm 目录，第四、七行在 Gateway 目录，第五行在前端目录运行。技能列表 100ms 用例在跨系统挂载上曾超时一次，单独重跑通过，保留原门槛。

## 上线复核

1. 确认实际入口与镜像。企业 Compose 重建 user-web 和 execution，更新 Gateway、AgentServer、Web Server；Lite 重新装配。保留原镜像、前端与版本清单以便同时回退。
2. 只使用单容器 0.2.8 时，在本目录执行 `docker build -f Dockerfile.compat-web -t kb-suite/swarm:stream-local .`，构建工具镜像需带 Git。显式设置 KBS_COMPAT_SWARM_IMAGE 后重建旧版服务，恢复原标签即可回退。该镜像只调整 Python Web 转发，不自动获得企业运行时和前端补丁。其他版本需核对基线，禁止强制套用。
3. 同一模型和固定合成题分别压测单路与多路，记录首响应头、首正文、整轮结束、超时及网关错误。并行记录各入口首次写入时间与上游连接状态。核验流式传输时，比较真实前端所用协议。
4. 对照 AgentServer 的 cold start、registry 和 chat timing 日志，分辨冷启动等待、创建时间、首次模型/工具事件与首段正文。首事件时间从流处理入口起算，包含前置步骤；不是模型服务端推理耗时。模型客户端和工具执行器需分别提供实际调用计时。
5. 出现 502 时核对上游连接、响应头、断连时刻和进程日志，禁止自动重放聊天 POST。仅在单机出现可重复的 CPU、内存、I/O 争用且分离后有改善时考虑拆机。
