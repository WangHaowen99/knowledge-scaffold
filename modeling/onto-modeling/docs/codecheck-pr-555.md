# PR #555 CodeCheck 处理记录

输入为用户导出的 334 条未解决记录，定位基线为集成分支 `ceff31e68`。下表编号是 Excel 原行号（含标题行），没有复制代码片段或审计账号。

按用户要求将范围收回至告警直接对应的最小修改。此前额外的运行时加固和导入优先级调整已撤回，保留原有业务和环境行为。导出清单中 275 条有对应代码处理，59 条保留原行为并列出复扫或审核依据；这不是平台已关闭数量。未添加规则排除、全局忽略或新的 NOSONAR。

## 修复范围

修复复杂条件、复杂推导式、字典访问、可变默认值、异常重复捕获、不可达代码、赋值 lambda、海象运算符、六项返回值、CLI 输出。插件 tar 读取改为流式数量/体积检查；状态临时文件正常和失败路径均清理；测试凭据改为运行时生成。

命令执行热点保留原调用、PATH 查找、Git 配置和环境继承行为，显式 shell=False 与原参数列表一致。Docker 绝对路径仍由原 PATH 的 which 结果确定；不新增命令白名单、系统路径限定、环境隔离或代理/跳转限制。

## 保留原行为的范围

- 连接器发送端打包、凭据库损坏记录处理/字段合并规则、Git 环境与 PATH、健康探针代理与跳转均恢复原实现。
- vendor、CLI 和测试加载路径恢复原优先级，模块重名提示保留供平台审查；不以调整依赖版本来源规避提示。
- 删除仅服务于额外加固的测试，保留原测试和告警直接对应的边界验证。

## 保留热点的审查边界

- tar 写入、测试内自建包读取清单，以及 SSE Channel 订阅被扫描器按通用资源模式提示，保留其行为。
- 认证字段的 required/invalid 状态和 password_change_required 的非法类型反例继续测试；不能删除校验覆盖。
- 保留 SSRF 的文档地址和标准元数据地址反例，仅使用替身解析，不连接远程测试系统。
- 保留网关内部 HTTP 健康探针及对应测试；实际服务没有 TLS 配置，需按集群网络边界审核。
- 凭据库保留 AES-GCM、随机密钥/nonce 和 AAD 绑定，不能为关闭热点而移除认证加密。
- Docker 测试床代码已检查，但本轮未启动数据库容器，不能声称真实 MySQL/PostgreSQL 集成通过。

## 已完成验证

- 基础回归 77 项通过，数据源与 schema 回归 73 项通过。
- 流程、schema 和公共本体插件回归 216 项通过。
- 继承、插件数据、数据源和确定性契约回归 546 项通过。
- 会话、变更集、配额、报告和工具回归 539 项通过。
- Consumer 确定性执行和参数回归 219 项通过，评测映射一致性 6 项通过。
- 压缩包、临时文件、模块优先级和参数边界专项 16 项通过。

- 最终 CLI 输出、参数边界与微调相关回归 414 项通过。

上述各组存在重叠，不累计成唯一用例总数。验证使用 Linux Python 3.12 环境；没有执行远端扫描、真实数据库测试床、线上部署或浏览器业务验收。


## 本轮范围收回与验证

本轮只撤回多加的限制和导入行为变化。解包侧流式计数/既有大小上限、资源上下文关闭、状态临时文件清理，以及等价条件/推导式重构继续保留。原有的异常恢复规则、依赖优先级、发送端打包与部署健康检查不扩大修改范围。

此前 165/186/351/91/44/142 项等加固版本结果不作为本轮最终代码的通过证据。本轮在隔离的最终源码副本中验证：数据源、凭据库、继承保护、插件数据、确定性契约和公共本体插件 376 项通过；CLI、schema 对齐和语义规则 152 项通过。新增的驱动兼容性断言确认 vendor 目录仍优先于同名后备模块。

恢复核对：凭据库、驱动 worker、健康探针及其部署测试与修改前文件内容一致；发送端 pack_tar、SSE channel_stream 和依赖守卫 check 与原函数结构一致，Git 调用仅显式写出默认的 shell=False。原有模块加载优先级、PATH 查找与配置继承已恢复。并行工作区修改未混入本轮验证或提交。代码整改不代替平台安全热点审核，后续由用户触发复扫。

## 逐项对应

| 导出行 | 文件与原行号 | 处理 | 依据 |
| --- | --- | --- | --- |
| 2 | `modeling/onto-modeling/backend/app/connector_gateway/plugins.py:234` | 代码处理 | 流式读取未压缩 tar，边读边限制成员数和总大小；拒绝非法路径、链接、设备和截断内容。 |
| 3 | `modeling/onto-modeling/backend/app/services/datasources.py:316` | 保留原行为；待审核 | 发送端恢复原打包行为；此处创建 tar，不是展开外部压缩包，保留供平台审查。 |
| 4 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:111` | 保留原行为；待审核 | 仅写 tar、追加合成测试成员或读取成员清单；未展开外部文件。保留扫描供审查。 |
| 5 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:322` | 保留原行为；待审核 | 仅写 tar、追加合成测试成员或读取成员清单；未展开外部文件。保留扫描供审查。 |
| 6 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:322` | 保留原行为；待审核 | 仅写 tar、追加合成测试成员或读取成员清单；未展开外部文件。保留扫描供审查。 |
| 7 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:334` | 保留原行为；待审核 | 仅写 tar、追加合成测试成员或读取成员清单；未展开外部文件。保留扫描供审查。 |
| 8 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:193` | 保留原行为；待审核 | 仅写 tar、追加合成测试成员或读取成员清单；未展开外部文件。保留扫描供审查。 |
| 9 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:196` | 保留原行为；待审核 | 仅写 tar、追加合成测试成员或读取成员清单；未展开外部文件。保留扫描供审查。 |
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
| 53 | `modeling/onto-modeling/backend/app/services/streams.py:355` | 保留原行为；待审核 | 恢复原 open/try/finally/unsubscribe，正常和异常路径已有退订；不是文件句柄。 |
| 54 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:48` | 代码处理 | Docker 由 which 解析绝对路径；找不到时明确跳过测试床，不回退裸命令。 |
| 55 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:249` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
| 56 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:249` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
| 57 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:250` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
| 58 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:250` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
| 59 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:253` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
| 60 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:254` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
| 61 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:370` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
| 62 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:115` | 保留原行为；待审核 | 合成 DNS/SSRF 测试：文档保留地址或标准元数据地址反例。只走替身解析与拒绝分支。 |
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
| 272 | `modeling/onto-modeling/backend/app/connector_gateway/source/worker.py:42` | 保留原行为；待审核 | 已撤回搜索顺序和导入方式调整，保持原有模块优先级；修改优先级会影响同名依赖，不按纯规范整改处理。 |
| 273 | `modeling/onto-modeling/backend/scripts/onto-deterministic-check.py:15` | 保留原行为；待审核 | 已撤回搜索顺序和导入方式调整，保持原有模块优先级；修改优先级会影响同名依赖，不按纯规范整改处理。 |
| 274 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:1133` | 保留原行为；待审核 | 已撤回搜索顺序和导入方式调整，保持原有模块优先级；修改优先级会影响同名依赖，不按纯规范整改处理。 |
| 275 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:1172` | 保留原行为；待审核 | 已撤回搜索顺序和导入方式调整，保持原有模块优先级；修改优先级会影响同名依赖，不按纯规范整改处理。 |
| 276 | `modeling/onto-modeling/plugins/build_pack.py:23` | 保留原行为；待审核 | 已撤回搜索顺序和导入方式调整，保持原有模块优先级；修改优先级会影响同名依赖，不按纯规范整改处理。 |
| 277 | `modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py:31` | 保留原行为；待审核 | 已撤回搜索顺序和导入方式调整，保持原有模块优先级；修改优先级会影响同名依赖，不按纯规范整改处理。 |
| 278 | `modeling/onto-modeling/backend/tests/test_ds_toolkit.py:34` | 代码处理 | 动态 __import__ 改为明确的普通模块导入。 |
| 279 | `modeling/onto-modeling/backend/tests/test_schema_reconcile.py:236` | 代码处理 | 动态 __import__ 改为明确的普通模块导入。 |
| 280 | `modeling/deploy/cce/install-cce.py:557` | 保留原行为；待审核 | 恢复原无凭据内部 HTTP 健康探针及断言，保留代理/跳转行为；TLS 改造不属于本轮。 |
| 281 | `modeling/deploy/cce/tests/test_contract.py:842` | 保留原行为；待审核 | 恢复原无凭据内部 HTTP 健康探针及断言，保留代理/跳转行为；TLS 改造不属于本轮。 |
| 282 | `modeling/deploy/cce/tests/test_contract.py:843` | 保留原行为；待审核 | 恢复原无凭据内部 HTTP 健康探针及断言，保留代理/跳转行为；TLS 改造不属于本轮。 |
| 283 | `modeling/onto-modeling/backend/app/kernel_guards/dependency_check.py:12` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 284 | `modeling/onto-modeling/backend/app/kernel_guards/dependency_check.py:28` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 285 | `modeling/onto-modeling/backend/app/kernel_guards/dependency_check.py:36` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 286 | `modeling/onto-modeling/backend/app/services/dependencies/materials.py:53` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 287 | `modeling/onto-modeling/backend/tests/test_artifact_verification.py:190` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 288 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:200` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 289 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:203` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 290 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:223` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 291 | `modeling/onto-modeling/backend/tests/test_dependency_materials.py:252` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 292 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:218` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 293 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:549` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 294 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:906` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 295 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:2415` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 296 | `modeling/onto-modeling/backend/tests/test_deterministic_contract.py:2424` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 297 | `modeling/onto-modeling/backend/tests/test_domain_extend_pack.py:100` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 298 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:48` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 299 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:70` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 300 | `modeling/onto-modeling/backend/tests/test_ds_db_integration.py:75` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 301 | `modeling/onto-modeling/backend/tests/test_ds_toolkit.py:43` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 302 | `modeling/onto-modeling/backend/tests/test_pack_data.py:35` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 303 | `modeling/onto-modeling/backend/tests/test_pack_data_storage.py:44` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 304 | `modeling/onto-modeling/backend/tests/test_pack_pages.py:142` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 305 | `modeling/onto-modeling/backend/tests/test_pack_pages.py:150` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 306 | `modeling/onto-modeling/backend/tests/test_review_integrity.py:243` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 307 | `modeling/onto-modeling/backend/tests/test_schema_reconcile.py:237` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 308 | `modeling/onto-modeling/backend/tests/test_schema_reconcile_scan.py:446` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 309 | `modeling/onto-modeling/backend/tests/test_semantic_rules.py:329` | 保留原行为；待审核 | 恢复原命令输入、PATH 和配置继承行为，不增加白名单或隔离限制；保留参数数组、显式 shell=False 及相关超时。必要调用待平台复扫/审查。 |
| 310 | `modeling/onto-modeling/backend/app/connector_gateway/vault.py:102` | 保留原行为；待审核 | 恢复原 AES-GCM 调用、损坏记录处理及合并规则；扫描器要求审查加密安全，未要求新增字段/密文上限或更改异常恢复。 |
| 311 | `modeling/onto-modeling/backend/app/connector_gateway/vault.py:116` | 保留原行为；待审核 | 恢复原 AES-GCM 调用、损坏记录处理及合并规则；扫描器要求审查加密安全，未要求新增字段/密文上限或更改异常恢复。 |
| 312 | `modeling/onto-modeling/backend/tests/test_ds_db_unit.py:20` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 313 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:139` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 314 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:141` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 315 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:144` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 316 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:145` | 保留原行为；待审核 | password 是 API 字段名，其值为 required/invalid 校验状态；不是认证凭据。 |
| 317 | `modeling/onto-modeling/backend/tests/test_ds_gateway.py:147` | 保留原行为；待审核 | password 是 API 字段名，其值为 required/invalid 校验状态；不是认证凭据。 |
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
| 328 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:158` | 保留原行为；待审核 | password 是 API 字段名，其值为 required/invalid 校验状态；不是认证凭据。 |
| 329 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:160` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 330 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:197` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 331 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:198` | 保留原行为；待审核 | password 是 API 字段名，其值为 required/invalid 校验状态；不是认证凭据。 |
| 332 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:214` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 333 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:219` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 334 | `modeling/onto-modeling/backend/tests/test_ds_kernel.py:315` | 代码处理 | 隔离测试使用运行时随机合成凭据；正确/错误值、子进程和遮蔽断言保持一致。 |
| 335 | `modeling/onto-modeling/backend/tests/test_first_login_gate.py:64` | 保留原行为；待审核 | password_change_required 是布尔状态字段；字符串 yes 用于验证非法类型被拒绝。 |
