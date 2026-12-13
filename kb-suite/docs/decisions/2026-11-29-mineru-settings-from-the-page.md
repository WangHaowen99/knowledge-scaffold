# MinerU 地址在知识库页设置，对所有知识后端生效

> 历史架构决策。`kb-service` 的设置和存储说明已失效。当前支持范围见[当前说明](../workswarm-knowledge-retirement.md)。

日期：2026-11-29

## 背景

MinerU 单独部署，`kbsuite.sh` 不构建也不启动它。原来每个知识后端从各自的部署配置读 MinerU：kb-service 用 `KBS_MINERU_*`，平台知识管线用 `DAP_MINERU_*`，WeKnora 不用 MinerU。部署完再接 MinerU，要改环境文件、重跑部署命令，三个后端要分别配，平台知识管线的地址还会被 `up-dap` 清掉。

## 决定

- 知识库页左栏加「MinerU」设置：访问地址、连通性测试、解析模式（Pipeline / Hybrid / VLM）、启用开关。只做这一份全局设置，不做每个知识库单独的开关。
- 设置保存在 kb-gateway（数据卷 `kb-gateway-state`），gateway 交给每个声明 `mineru.settings` 的后端：保存时交一次，后端每次变得可用时再交一次（契约 knowledge-provider/v1 第 9.9 节）。
- 各后端自己保存、运行中生效：kb-service 存在自己的数据库里；WeKnora 适配服务写 WeKnora 租户的解析引擎配置和各知识库的解析规则；平台知识管线的适配服务写平台数据库的 `settings.mineru_config`（带 `source: kb-suite` 标记，`up-dap` 保留它）。
- 连通性测试由每个后端从自己的网络访问 MinerU，分别给出结果；容器里的回环地址直接拒绝。
- 解析模式要先校验：mineru-api 3.x 不报告模型和加速卡，gateway 用所选模式实际解析一页合成 PDF。失败（如缺少视觉大模型权重）的模式不能保存；一页超过 40 秒或 90 秒内没完成标为很慢。
- 连通性测试和模式校验的结果按地址保存在 gateway 里，直到用户重新测试；打开设置页不访问 MinerU，也不自动校验（自动试解析要十几秒，打开页面会像卡住）。还没保存过设置时启用开关默认关闭。
- WeKnora 的 SSRF 白名单只能在部署时设：compose 默认放行 `host.docker.internal`，其他内网地址用 `KBS_MINERU_SSRF_ALLOW`；适配服务拒绝指向这些地址的网址导入。
- 页面没保存过设置时，各后端仍用部署配置。

## 考虑过的其他做法

- 页面分别写各后端的 `/v1/settings`：没有统一的保存位置，部分失败时各后端不一致，新加后端要单独再配。
- 平台知识管线加一个写 MinerU 配置的接口：要改 agent-solution 里的平台代码；适配服务直接写那一行，和 `up-dap` 写模型配置是同一种做法。
- 每个知识库单独开关 MinerU：工作量大，当前需求是整套部署统一。

## 影响

- 平台知识管线的适配服务需要平台数据库的连接信息（`DA_KB_PG_*`），并新增依赖 asyncpg（与 kb-service 同版本范围）。
- 引擎（DA-java、Loop Forest）和 WorkSwarm 自身不调用 MinerU：DA-java 的知识库工具经 kb-gateway 到后端，Swarm 的对话附件用自己的 PDF 读取和 OCR。MinerU 设置只影响后端解析文档的结果。
- 解析模式在 CPU 上只建议 Pipeline；Hybrid、VLM 要有 GPU / NPU 的 MinerU。
