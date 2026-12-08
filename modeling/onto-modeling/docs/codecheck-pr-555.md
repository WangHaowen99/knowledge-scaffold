# PR #555 CodeCheck 处理记录

输入为用户导出的 334 条未解决记录，定位基线为集成分支 `ceff31e68`。下表编号是 Excel 原行号（含标题行），没有复制代码片段或审计账号。

第一轮对 281 条做代码处理；本轮继续对其余 53 条补充加固、专项测试或误报核验，逐项结果见下表。代码与本地验证不能修改平台审核状态，也不能证明告警已消除；334 条最终结果均以远端复扫及审核为准。未添加规则排除、全局忽略或新的 NOSONAR。

## 修复范围

修复复杂条件、复杂推导式、字典访问、可变默认值、异常重复捕获、不可达代码、赋值 lambda、海象运算符、六项返回值、模块搜索顺序和 CLI 输出。插件 tar 读取改为流式数量/体积检查；状态临时文件正常和失败路径均清理；测试凭据改为运行时生成。

命令执行热点保留真实集成行为，补齐 shell=False 和超时，生产 Git 调用与只读断言使用明确的系统工具路径。参数数组不会让 Python 隐式解析 shell；这不等于被测 CLI 或 Docker 内部不执行命令，也不等于任意输入都可信。

## 剩余 53 条的补充整改

- 压缩包：发送侧增加成员、展开字节数和 tar 实际写入上限，流式读取普通文件并拒绝最终路径符号链接；测试内的包生成与读取补充大小、数量断言。
- SSE：用订阅上下文明确申请与释放范围，新增异常和任务取消后订阅数归零的测试。
- 命令：来源读取仅允许固定形状的 ls-tree/cat-file、校验提交摘要与相对路径；提交守卫隔离 Git 环境，并在锁文件存在但不可读时拒绝通过。CLI 测试增加文件入口白名单、符号链接拒绝与环境隔离，保持真实进程调用可见。
- 健康探针：仅访问声明的内部服务及端口，校验 release，禁用代理和重定向，使用 with 关闭响应；当前服务没有 TLS listener，因此仍保留无凭据的内部 HTTP 健康检查。此项需要平台按该真实边界审核，不能只把 URL 改为 HTTPS。
- 加密：保留 AES-256-GCM 格式，增加密文读取上限、文件身份检查、解密后的字段验证、合并后数量限制和随机临时文件失败清理。新增 nonce 随机性、密文篡改、引用绑定及写入失败测试。
- 测试误报：required/invalid 断言与认证字段分开，仍检查完整字段集合和值；password_change_required 的非法类型反例扩大到五种输入。文档地址和标准元数据地址反例明确为合成 DNS/SSRF 测试，并验证策略检查不调用 DNS 或网络连接，增加 IPv4 映射 IPv6 反例。

这些改动没有删除必要的进程调用、认证加密、HTTP 可达性检查或安全反例。因此静态安全热点可能继续报告原调用，需要在平台标记审核结论；本记录不代替该操作。当前内置浏览器工具仅能请求打开报告，未提供读取和审核操作接口，平台状态未能确认。

## 已完成验证

- 基础回归 77 项通过，数据源与 schema 回归 73 项通过。
- 流程、schema 和公共本体插件回归 216 项通过。
- 继承、插件数据、数据源和确定性契约回归 546 项通过。
- 会话、变更集、配额、报告和工具回归 539 项通过。
- Consumer 确定性执行和参数回归 219 项通过，评测映射一致性 6 项通过。
- 压缩包、临时文件、模块优先级和参数边界专项 16 项通过。

- 最终 CLI 输出、参数边界与微调相关回归 414 项通过。

上述各组存在重叠，不累计成唯一用例总数。验证使用 Linux Python 3.12 环境；没有执行远端扫描、真实数据库测试床、线上部署或浏览器业务验收。


本轮补充验证（Linux Python 3.12）：

- 初始资源、加密、订阅和进程加固回归：165 项通过。
- 数据源、事件流、继承保护与插件数据回归：186 项通过。
- CLI、确定性契约、schema 与语义规则回归：351 项通过。
- 最终来源命令与守卫加固回归：91 项通过。
- 网关/内核/专项组合重跑：44 项通过。此前另一组运行中，插件信任用例出现一次 installed=false（71 通过、1 失败、7 跳过）；单项重跑和相关模块整组重跑均通过，保留为未定位的时序不稳定记录，未通过等待或删除断言掩盖。
- 真实数据库测试床：7 项因无测试床条件跳过，不计入通过。
- CCE 健康探针：固定目标、拒绝任意目标与重试行为 3 项定向测试通过。完整模块基线的 18 重 mock 上下文超过编译限制，改为等价 ExitStack 后保留全部断言；初跑 140 项通过、2 项因缺 Helm 失败，临时使用官方校验过的 Helm v3.16.4 后完整 142 项通过。此为契约与本地模板测试，不代表真实集群部署验收。

本轮分组测试也存在重叠。专项测试位于 `backend/tests/test_codecheck_hotspots.py`。所有测试只使用合成内容；未运行客户环境、真实数据库或线上部署。

## 逐项对应

| 导出行 | 文件与原行号 | 处理 | 依据 |
| --- | --- | --- | --- |
| 2 | `modeling/onto-modeling/backend/app/connector_gateway/plugins.py:234` | 代码处理 | 流式读取未压缩 tar，边读边限制成员数和总大小；拒绝非法路径、链接、设备和截断内容。 |
| 3 | `modeling/onto-modeling/backend/app/services/datasources.py:316` | 补充加固；待复扫 | 发送侧限制成员数、展开大小和实际 tar 写入大小，流式读取并拒绝符号链接；超限和确定性打包回归通过。 |
| 4 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:111` | 补充核验；待审核 | 测试仅处理自建合成包；生成侧及读取侧补充大小/成员断言，读取用上下文和流式迭代。写 tar 调用仍需平台审核。 |
| 5 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:322` | 补充核验；待审核 | 测试仅处理自建合成包；生成侧及读取侧补充大小/成员断言，读取用上下文和流式迭代。写 tar 调用仍需平台审核。 |
| 6 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:322` | 补充核验；待审核 | 测试仅处理自建合成包；生成侧及读取侧补充大小/成员断言，读取用上下文和流式迭代。写 tar 调用仍需平台审核。 |
| 7 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:334` | 补充核验；待审核 | 测试仅处理自建合成包；生成侧及读取侧补充大小/成员断言，读取用上下文和流式迭代。写 tar 调用仍需平台审核。 |
| 8 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:193` | 补充核验；待审核 | 测试仅处理自建合成包；生成侧及读取侧补充大小/成员断言，读取用上下文和流式迭代。写 tar 调用仍需平台审核。 |
| 9 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:196` | 补充核验；待审核 | 测试仅处理自建合成包；生成侧及读取侧补充大小/成员断言，读取用上下文和流式迭代。写 tar 调用仍需平台审核。 |
| 10 | `modeling/onto-modeling/backend/tests/test_ds_db_unit.py:20` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 11 | `modeling/onto-modeling/backend/app/services/deterministic_drafts.py:124` | 代码处理 | os.open 显式传入 0600；保留只读和 O_NOFOLLOW 标志。 |
| 12 | `modeling/onto-modeling/assets/packs/scenario-builder/scripts/upstream_materials.py:52` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 13 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/state_helper.py:279` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 14 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/state_helper.py:285` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 15 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/state_helper.py:418` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 16 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/state_helper.py:621` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 17 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/state_helper.py:287` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 18 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/state_helper.py:609` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 19 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/state_helper.py:835` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 20 | `modeling/onto-modeling/backend/app/kernel_guards/dependency_check.py:70` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 21 | `modeling/onto-modeling/backend/scripts/onto-deterministic-check.py:40` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 22 | `modeling/onto-modeling/plugins/build_pack.py:116` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 23 | `modeling/onto-modeling/plugins/build_pack.py:118` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 24 | `modeling/onto-modeling/plugins/build_pack.py:120` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 25 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:529` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 26 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:551` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 27 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:552` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 28 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:553` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 29 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:557` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 30 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:559` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 31 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:561` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 32 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:563` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 33 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:565` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 34 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:567` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 35 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:568` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 36 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:976` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 37 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1215` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 38 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1219` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 39 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1221` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 40 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1225` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 41 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1236` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 42 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1237` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 43 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1240` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 44 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1243` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 45 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1246` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 46 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1248` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 47 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1250` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 48 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1252` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 49 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:1260` | 代码处理 | 使用独立 logging.Logger 和临时 StreamHandler；保持 stdout/stderr 原协议且关闭 handler。 |
| 50 | `modeling/onto-modeling/backend/tests/autobuild_helpers.py:87` | 代码处理 | 测试引擎辅助检查改为显式 AssertionError，优化运行模式也不移除断言。 |
| 51 | `modeling/onto-modeling/backend/app/services/dependencies/storage.py:33` | 代码处理 | NamedTemporaryFile 上下文关闭文件，fsync 后原子替换，finally 清理失败残留。 |
| 52 | `modeling/onto-modeling/backend/app/connector_gateway/plugins.py:234` | 代码处理 | tarfile.open 与成员文件都由 with 管理，正常及异常退出均关闭。 |
| 53 | `modeling/onto-modeling/backend/app/services/streams.py:355` | 补充修复；待复扫 | Channel.subscription 上下文统一退订；异常与任务取消后订阅计数归零通过。 |
| 54 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:48` | 代码处理 | Docker 由 which 解析绝对路径；找不到时明确跳过测试床，不回退裸命令。 |
| 55 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:249` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 56 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:249` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 57 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:250` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 58 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:250` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 59 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:253` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 60 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:254` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 61 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:370` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 62 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:115` | 反例核验；待审核 | 保留文档地址和标准元数据地址，策略用替身解析；新增禁止实际 DNS/网络连接及 IPv4 映射 IPv6 拦截验证。 |
| 63 | `modeling/onto-modeling/backend/tests/test_dependency_bindings.py:24` | 代码处理 | 默认值改为 None，函数体内选取原默认配置。 |
| 64 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:134` | 代码处理 | 默认值改为 None，函数体内选取原默认配置。 |
| 65 | `modeling/onto-modeling/backend/tests/test_update_on_new_materials.py:59` | 代码处理 | 默认值改为 None，函数体内选取原默认配置。 |
| 66 | `consumer/backend/agent/direct_execution/service.py:516` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 67 | `consumer/backend/agent/direct_execution/service.py:1463` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 68 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/flow_state.py:194` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 69 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/flow_state.py:202` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 70 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/flow_state.py:415` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 71 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/flow_state.py:628` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 72 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/flow_state.py:633` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 73 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/inherited_tables.py:41` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 74 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/ontology_checker.py:596` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 75 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:1141` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 76 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:1607` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 77 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/verify_artifacts.py:156` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 78 | `modeling/onto-modeling/backend/app/connector_gateway/plugins.py:244` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 79 | `modeling/onto-modeling/backend/app/kernel/artifacts/flowchart.py:795` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 80 | `modeling/onto-modeling/backend/app/kernel/artifacts/flowchart.py:801` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 81 | `modeling/onto-modeling/backend/app/kernel/changesets/repair.py:37` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 82 | `modeling/onto-modeling/backend/app/kernel/changesets/service.py:111` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 83 | `modeling/onto-modeling/backend/app/kernel/changesets/service.py:261` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 84 | `modeling/onto-modeling/backend/app/kernel/changesets/service.py:706` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 85 | `modeling/onto-modeling/backend/app/kernel_guards/_guard_common.py:934` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 86 | `modeling/onto-modeling/backend/app/routers/sessions.py:85` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 87 | `modeling/onto-modeling/backend/app/services/agent_sessions.py:2134` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 88 | `modeling/onto-modeling/backend/app/services/agent_sessions.py:2387` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 89 | `modeling/onto-modeling/backend/app/services/agent_sessions.py:2695` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 90 | `modeling/onto-modeling/backend/app/services/agent_sessions.py:2720` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 91 | `modeling/onto-modeling/backend/app/services/agent_sessions.py:2831` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 92 | `modeling/onto-modeling/backend/app/services/agent_sessions.py:2870` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 93 | `modeling/onto-modeling/backend/app/services/autobuild/review.py:490` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 94 | `modeling/onto-modeling/backend/app/services/conversation_store.py:245` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 95 | `modeling/onto-modeling/backend/app/services/datasources.py:105` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 96 | `modeling/onto-modeling/backend/app/services/dependencies/catalog.py:79` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 97 | `modeling/onto-modeling/backend/app/services/dependencies/catalog.py:132` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 98 | `modeling/onto-modeling/backend/app/services/dependencies/catalog.py:153` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 99 | `modeling/onto-modeling/backend/app/services/dependencies/hub.py:37` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 100 | `modeling/onto-modeling/backend/app/services/dependencies/materialize.py:45` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 101 | `modeling/onto-modeling/backend/app/services/dependencies/materialize.py:52` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 102 | `modeling/onto-modeling/backend/app/services/dependencies/materialize.py:135` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 103 | `modeling/onto-modeling/backend/app/services/dependencies/merge.py:116` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 104 | `modeling/onto-modeling/backend/app/services/dependencies/merge.py:143` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 105 | `modeling/onto-modeling/backend/app/services/dependencies/operations.py:113` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 106 | `modeling/onto-modeling/backend/app/services/dependencies/operations.py:122` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 107 | `modeling/onto-modeling/backend/app/services/dependencies/protection.py:153` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 108 | `modeling/onto-modeling/backend/app/services/dependencies/references.py:63` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 109 | `modeling/onto-modeling/backend/app/services/dependencies/references.py:66` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 110 | `modeling/onto-modeling/backend/app/services/dependencies/references.py:96` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 111 | `modeling/onto-modeling/backend/app/services/dependencies/references.py:99` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 112 | `modeling/onto-modeling/backend/app/services/dependencies/research.py:35` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 113 | `modeling/onto-modeling/backend/app/services/dependencies/updates.py:30` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 114 | `modeling/onto-modeling/backend/app/services/dependencies/updates.py:46` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 115 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:924` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 116 | `modeling/onto-modeling/backend/app/services/deterministic_drafts.py:65` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 117 | `modeling/onto-modeling/backend/app/services/deterministic_verification.py:320` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 118 | `modeling/onto-modeling/backend/app/services/flow/need.py:76` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 119 | `modeling/onto-modeling/backend/app/services/pack_data.py:174` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 120 | `modeling/onto-modeling/backend/app/services/pack_data.py:341` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 121 | `modeling/onto-modeling/backend/app/services/pack_data.py:347` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 122 | `modeling/onto-modeling/backend/app/services/packs/files.py:149` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 123 | `modeling/onto-modeling/backend/app/services/packs/manifest.py:422` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 124 | `modeling/onto-modeling/backend/app/services/packs/project_settings.py:54` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 125 | `modeling/onto-modeling/backend/app/services/packs/project_settings.py:170` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 126 | `modeling/onto-modeling/backend/app/services/packs/project_settings.py:190` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 127 | `modeling/onto-modeling/backend/app/services/packs/ui.py:230` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 128 | `modeling/onto-modeling/backend/app/services/packs/ui.py:251` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 129 | `modeling/onto-modeling/backend/app/services/report_items.py:85` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 130 | `modeling/onto-modeling/backend/app/services/report_items.py:90` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 131 | `modeling/onto-modeling/backend/app/services/session_host/completion.py:22` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 132 | `modeling/onto-modeling/backend/app/services/session_host/completion.py:30` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 133 | `modeling/onto-modeling/backend/app/services/session_host/exec_records.py:448` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 134 | `modeling/onto-modeling/backend/app/services/session_host/question_gate.py:147` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 135 | `modeling/onto-modeling/backend/app/services/session_host/repetition.py:280` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 136 | `modeling/onto-modeling/backend/app/services/studio_form.py:64` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 137 | `modeling/onto-modeling/backend/tests/test_publish_readiness.py:262` | 代码处理 | 按业务含义拆分条件，保留类型短路与 await 后的状态复查位置。 |
| 138 | `modeling/onto-modeling/backend/app/services/dependencies/operations.py:77` | 代码处理 | 以 NamedTuple 封装六项返回值，兼容现有解包调用。 |
| 139 | `modeling/onto-modeling/backend/tests/test_dependency_scale.py:80` | 代码处理 | 以 NamedTuple 封装六项返回值，兼容现有解包调用。 |
| 140 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:460` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 141 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:461` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 142 | `modeling/onto-modeling/backend/app/routers/files.py:382` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 143 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:1321` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 144 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:1322` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 145 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:1350` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 146 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:1351` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 147 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:1830` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 148 | `modeling/onto-modeling/backend/app/services/pack_data.py:281` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 149 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:1963` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 150 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:1966` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 151 | `modeling/onto-modeling/backend/tests/test_flow_split.py:221` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 152 | `modeling/onto-modeling/backend/tests/test_reuse_import_fields.py:213` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 153 | `modeling/onto-modeling/backend/tests/test_reuse_import_fields.py:214` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 154 | `modeling/onto-modeling/backend/tests/test_reuse_import_fields.py:219` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 155 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:853` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 156 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:854` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 157 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:855` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 158 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:856` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 159 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:857` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 160 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:858` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 161 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:861` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 162 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:873` | 代码处理 | 使用 get/setdefault、命名取值或显式存在断言；保持正常输入的值。 |
| 163 | `modeling/onto-modeling/backend/tests/test_reuse_import_fields.py:138` | 代码处理 | 保留生成器协议，空迭代放在预期异常之前，移除不可达 yield。 |
| 164 | `modeling/onto-modeling/backend/tests/test_rule_recovery_consistency.py:307` | 代码处理 | 保留生成器协议，空迭代放在预期异常之前，移除不可达 yield。 |
| 165 | `eval-service/tests/test_mapping_parity.py:38` | 代码处理 | 命名 lambda 改为普通函数。 |
| 166 | `modeling/onto-modeling/backend/tests/test_dev_skill.py:640` | 代码处理 | 命名 lambda 改为普通函数。 |
| 167 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:251` | 代码处理 | 命名 lambda 改为普通函数。 |
| 168 | `modeling/onto-modeling/backend/tests/test_publish_readiness.py:271` | 代码处理 | 命名 lambda 改为普通函数。 |
| 169 | `modeling/onto-modeling/backend/tests/test_schema_reconcile.py:237` | 代码处理 | 命名 lambda 改为普通函数。 |
| 170 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:507` | 代码处理 | 命名 lambda 改为普通函数。 |
| 171 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:762` | 代码处理 | 命名 lambda 改为普通函数。 |
| 172 | `modeling/onto-modeling/backend/app/routers/files.py:244` | 代码处理 | 赋值与控制条件分离，保留循环退出语义。 |
| 173 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:2013` | 代码处理 | 赋值与控制条件分离，保留循环退出语义。 |
| 174 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:2132` | 代码处理 | 赋值与控制条件分离，保留循环退出语义。 |
| 175 | `modeling/onto-modeling/backend/app/services/report_items.py:29` | 代码处理 | 赋值与控制条件分离，保留循环退出语义。 |
| 176 | `modeling/onto-modeling/backend/app/services/report_items.py:51` | 代码处理 | 赋值与控制条件分离，保留循环退出语义。 |
| 177 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:271` | 代码处理 | 赋值与控制条件分离，保留循环退出语义。 |
| 178 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:752` | 代码处理 | 赋值与控制条件分离，保留循环退出语义。 |
| 179 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:1723` | 代码处理 | 业务函数抛专用参数异常或 ValueError，入口转换为原退出码/错误协议。 |
| 180 | `modeling/onto-modeling/plugins/build_pack.py:91` | 代码处理 | 业务函数抛专用参数异常或 ValueError，入口转换为原退出码/错误协议。 |
| 181 | `modeling/onto-modeling/backend/app/governance/quota.py:661` | 代码处理 | 统一异常处理，明确配额超限继续抛出，其余内部故障按原约定放行并记录。 |
| 182 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/inherited_tables.py:47` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 183 | `modeling/onto-modeling/backend/app/evidence/sources.py:266` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 184 | `modeling/onto-modeling/backend/app/services/dependencies/bindings.py:38` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 185 | `modeling/onto-modeling/backend/app/services/dependencies/materials.py:112` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 186 | `modeling/onto-modeling/backend/app/services/dependencies/materials.py:160` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 187 | `modeling/onto-modeling/backend/app/services/dependencies/protection.py:86` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 188 | `modeling/onto-modeling/backend/app/services/dependencies/references.py:85` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 189 | `modeling/onto-modeling/backend/app/services/dependencies/research.py:39` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 190 | `modeling/onto-modeling/backend/app/services/dependencies/storage.py:26` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 191 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:1966` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 192 | `modeling/onto-modeling/backend/app/services/pack_data.py:64` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 193 | `modeling/onto-modeling/backend/app/services/workspace/core.py:387` | 代码处理 | 移除 ValueError 已覆盖的 UnicodeError/UnicodeDecodeError。 |
| 194 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:25` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 195 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:28` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 196 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:31` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 197 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:32` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 198 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:81` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 199 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:91` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 200 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:101` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 201 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:104` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 202 | `modeling/onto-modeling/backend/tests/test_dependencies_api.py:106` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 203 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:321` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 204 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:322` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 205 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:343` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 206 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:346` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 207 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:349` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 208 | `modeling/onto-modeling/backend/tests/test_pack_data.py:149` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 209 | `modeling/onto-modeling/backend/tests/test_pack_data.py:224` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 210 | `modeling/onto-modeling/backend/tests/test_pack_data.py:273` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 211 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:110` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 212 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:248` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 213 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:257` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 214 | `modeling/onto-modeling/backend/tests/test_release_recommendations.py:44` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 215 | `modeling/onto-modeling/backend/tests/test_release_recommendations.py:52` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 216 | `modeling/onto-modeling/backend/tests/test_release_recommendations.py:58` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 217 | `modeling/onto-modeling/backend/tests/test_release_recommendations.py:63` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 218 | `modeling/onto-modeling/backend/tests/test_release_recommendations.py:68` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 219 | `modeling/onto-modeling/backend/tests/test_scripts_page.py:116` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 220 | `modeling/onto-modeling/backend/tests/test_scripts_page.py:121` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 221 | `modeling/onto-modeling/backend/tests/test_unchanged_extraction.py:63` | 代码处理 | 此处是 HTTP 路由或命令名称；改为 f-string，保留跨平台 URL 斜线语义。 |
| 222 | `modeling/onto-modeling/assets/packs/scenario-builder/scripts/upstream_materials.py:38` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 223 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/flow_state.py:471` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 224 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/onto_metamodel.py:403` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 225 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:576` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 226 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:757` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 227 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:764` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 228 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:1034` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 229 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:1278` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 230 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:1303` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 231 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/schema_reconcile.py:1788` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 232 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/semantic_issues.py:194` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 233 | `modeling/onto-modeling/assets/workspace-toolkit/scripts/source_extract.py:354` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 234 | `modeling/onto-modeling/backend/app/connector_gateway/server.py:260` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 235 | `modeling/onto-modeling/backend/app/connector_gateway/source/render.py:159` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 236 | `modeling/onto-modeling/backend/app/governance/agent_identity.py:246` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 237 | `modeling/onto-modeling/backend/app/kernel/artifacts/flowchart.py:631` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 238 | `modeling/onto-modeling/backend/app/kernel/writepath/tx.py:191` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 239 | `modeling/onto-modeling/backend/app/routers/studio.py:390` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 240 | `modeling/onto-modeling/backend/app/services/autobuild/hint.py:94` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 241 | `modeling/onto-modeling/backend/app/services/autobuild/runner.py:1498` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 242 | `modeling/onto-modeling/backend/app/services/dependencies/catalog.py:167` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 243 | `modeling/onto-modeling/backend/app/services/dependencies/operations.py:201` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 244 | `modeling/onto-modeling/backend/app/services/dependencies/operations.py:241` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 245 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:536` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 246 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:629` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 247 | `modeling/onto-modeling/backend/app/services/deterministic_contract.py:2011` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 248 | `modeling/onto-modeling/backend/app/services/deterministic_verification.py:157` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 249 | `modeling/onto-modeling/backend/app/services/deterministic_verification.py:390` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 250 | `modeling/onto-modeling/backend/app/services/engines/jiuwen_stream.py:14` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 251 | `modeling/onto-modeling/backend/app/services/flow/inbox.py:215` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 252 | `modeling/onto-modeling/backend/app/services/flow/state.py:153` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 253 | `modeling/onto-modeling/backend/app/services/flow/state.py:154` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 254 | `modeling/onto-modeling/backend/app/services/onto_mcp/change_jobs.py:372` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 255 | `modeling/onto-modeling/backend/app/services/onto_mcp/change_jobs.py:481` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 256 | `modeling/onto-modeling/backend/app/services/packs/checks.py:486` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 257 | `modeling/onto-modeling/backend/app/services/packs/files.py:122` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 258 | `modeling/onto-modeling/backend/app/services/research_view.py:247` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 259 | `modeling/onto-modeling/backend/app/services/session_host/injection.py:179` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 260 | `modeling/onto-modeling/backend/app/services/session_host/question_gate.py:142` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 261 | `modeling/onto-modeling/backend/tests/test_conditional_need.py:202` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 262 | `modeling/onto-modeling/backend/tests/test_dependency_scale.py:134` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 263 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:290` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 264 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:112` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 265 | `modeling/onto-modeling/backend/tests/test_ds_db_unit.py:128` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 266 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:183` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 267 | `modeling/onto-modeling/backend/tests/test_node_names_and_levels.py:135` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 268 | `modeling/onto-modeling/backend/tests/test_plugin_mode.py:726` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 269 | `modeling/onto-modeling/backend/tests/test_script_save_validation.py:258` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 270 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:165` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 271 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py:845` | 代码处理 | 拆为显式循环或命名中间值，保留顺序和首个匹配语义。 |
| 272 | `modeling/onto-modeling/backend/app/connector_gateway/source/worker.py:42` | 代码处理 | 移除 sys.path.insert(0)；驱动后置，固定同目录模块按明确文件路径加载。 |
| 273 | `modeling/onto-modeling/backend/scripts/onto-deterministic-check.py:15` | 代码处理 | 移除 sys.path.insert(0)；驱动后置，固定同目录模块按明确文件路径加载。 |
| 274 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:1133` | 代码处理 | 移除 sys.path.insert(0)；驱动后置，固定同目录模块按明确文件路径加载。 |
| 275 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:1172` | 代码处理 | 移除 sys.path.insert(0)；驱动后置，固定同目录模块按明确文件路径加载。 |
| 276 | `modeling/onto-modeling/plugins/build_pack.py:23` | 代码处理 | 移除 sys.path.insert(0)；驱动后置，固定同目录模块按明确文件路径加载。 |
| 277 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:31` | 代码处理 | 移除 sys.path.insert(0)；驱动后置，固定同目录模块按明确文件路径加载。 |
| 278 | `modeling/onto-modeling/backend/tests/test_ds_toolkit.py:34` | 代码处理 | 动态 __import__ 改为明确的普通模块导入。 |
| 279 | `modeling/onto-modeling/backend/tests/test_schema_reconcile.py:236` | 代码处理 | 动态 __import__ 改为明确的普通模块导入。 |
| 280 | `modeling/deploy/cce/install-cce.py:557` | 补充加固；待审核 | 探针固定服务/端口及合法 release、禁代理/跳转、上下文关闭响应；3 项契约通过。无 TLS listener，保留无凭据内部 HTTP。 |
| 281 | `modeling/deploy/cce/tests/test_contract.py:842` | 补充加固；待审核 | 探针固定服务/端口及合法 release、禁代理/跳转、上下文关闭响应；3 项契约通过。无 TLS listener，保留无凭据内部 HTTP。 |
| 282 | `modeling/deploy/cce/tests/test_contract.py:843` | 补充加固；待审核 | 探针固定服务/端口及合法 release、禁代理/跳转、上下文关闭响应；3 项契约通过。无 TLS listener，保留无凭据内部 HTTP。 |
| 283 | `modeling/onto-modeling/backend/app/kernel_guards/dependency_check.py:12` | 补充加固；待审核 | 守卫固定 Git 命令及 revision/path 范围、清除外部 Git 配置；锁存在但不可读和工具失败均拒绝；保护回归通过。 |
| 284 | `modeling/onto-modeling/backend/app/kernel_guards/dependency_check.py:28` | 补充加固；待审核 | 守卫固定 Git 命令及 revision/path 范围、清除外部 Git 配置；锁存在但不可读和工具失败均拒绝；保护回归通过。 |
| 285 | `modeling/onto-modeling/backend/app/kernel_guards/dependency_check.py:36` | 补充加固；待审核 | 守卫固定 Git 命令及 revision/path 范围、清除外部 Git 配置；锁存在但不可读和工具失败均拒绝；保护回归通过。 |
| 286 | `modeling/onto-modeling/backend/app/services/dependencies/materials.py:53` | 补充加固；待审核 | 仅允许固定只读 ls-tree/cat-file 参数，commit/blob 必须为完整摘要，路径规范化；禁外部 Git 配置并测试拒绝其他命令。 |
| 287 | `modeling/onto-modeling/backend/tests/test_artifact_verification.py:190` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 288 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:200` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 289 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:203` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 290 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:223` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 291 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:252` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 292 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:218` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 293 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:549` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 294 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:906` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 295 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:2415` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 296 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:2424` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 297 | `modeling/onto-modeling/backend/tests/test_domain_extend_pack.py:100` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 298 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:48` | 补充加固；待审核 | Docker 限系统工具路径和固定 compose 文件/子命令，清理隔离环境仅显式保留 Docker 连接选择；7 项真实库用例跳过。 |
| 299 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:70` | 补充加固；待审核 | Docker 限系统工具路径和固定 compose 文件/子命令，清理隔离环境仅显式保留 Docker 连接选择；7 项真实库用例跳过。 |
| 300 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:75` | 补充加固；待审核 | Docker 限系统工具路径和固定 compose 文件/子命令，清理隔离环境仅显式保留 Docker 连接选择；7 项真实库用例跳过。 |
| 301 | `modeling/onto-modeling/backend/tests/test_ds_toolkit.py:43` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 302 | `modeling/onto-modeling/backend/tests/test_pack_data.py:35` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 303 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:44` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 304 | `modeling/onto-modeling/backend/tests/test_pack_pages.py:142` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 305 | `modeling/onto-modeling/backend/tests/test_pack_pages.py:150` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 306 | `modeling/onto-modeling/backend/tests/test_review_integrity.py:243` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 307 | `modeling/onto-modeling/backend/tests/test_schema_reconcile.py:237` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 308 | `modeling/onto-modeling/backend/tests/test_schema_reconcile_scan.py:446` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 309 | `modeling/onto-modeling/backend/tests/test_semantic_rules.py:329` | 补充加固；待审核 | 保留真实 CLI/Git 调用和 shell=False/超时，增加相应脚本白名单、路径/符号链接校验或环境隔离；相关回归通过。 |
| 310 | `modeling/onto-modeling/backend/app/connector_gateway/vault.py:102` | 补充加固；待审核 | 保留 AES-GCM 与 ODS1 格式，增加密文/字段/合并上限、文件身份校验及临时写入失败清理；篡改、AAD/nonce 和失败回归通过。 |
| 311 | `modeling/onto-modeling/backend/app/connector_gateway/vault.py:116` | 补充加固；待审核 | 保留 AES-GCM 与 ODS1 格式，增加密文/字段/合并上限、文件身份校验及临时写入失败清理；篡改、AAD/nonce 和失败回归通过。 |
| 312 | `modeling/onto-modeling/backend/tests/test_ds_db_unit.py:20` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 313 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:139` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 314 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:141` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 315 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:144` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 316 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:145` | 断言调整；待复扫 | 完整字段集合与 required/invalid 值分开断言，保持原覆盖；该值为错误状态，不是凭据。 |
| 317 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:147` | 断言调整；待复扫 | 完整字段集合与 required/invalid 值分开断言，保持原覆盖；该值为错误状态，不是凭据。 |
| 318 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:175` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 319 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:183` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 320 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:347` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 321 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:349` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 322 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:362` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 323 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:409` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 324 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:426` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 325 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:136` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 326 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:151` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 327 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:154` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 328 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:158` | 断言调整；待复扫 | 完整字段集合与 required/invalid 值分开断言，保持原覆盖；该值为错误状态，不是凭据。 |
| 329 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:160` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 330 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:197` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 331 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:198` | 断言调整；待复扫 | 完整字段集合与 required/invalid 值分开断言，保持原覆盖；该值为错误状态，不是凭据。 |
| 332 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:214` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 333 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:219` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 334 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:315` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 335 | `modeling/onto-modeling/backend/tests/test_first_login_gate.py:64` | 反例增强；待复扫 | 非法布尔类型参数化为字符串、数字、None、列表和字典，均验证拒绝；不是密码内容。 |
