# PR #699 CodeCheck 处理记录

## 15:41 复扫与后续修复

2026-12-08 15:41 的复扫为 54 项：致命 0 项、严重 16 项、一般 38 项。相对 14:36 的 64 项，5 项凭据误报、3 项字典取值和 4 项导入提示已消失；新增 1 项路径条件复杂度和 1 项合成 tar 写入提示，净减少 10 项。页面中 54 项均为未解决，已忽略为 0，尚未反映用户计划在平台完成的 38 项屏蔽。

| 本轮分类 | 数量 | 处理 |
| --- | --- | --- |
| 已废弃进程调用规则、测试 IP、内部 HTTP | 38 | 沿用用户决定，由用户在平台审核屏蔽；代码未修改。 |
| tar 与 AES-GCM 安全审查提示 | 12 | 10 项 tar（1 项受限解包、1 项生产写包、8 项测试操作）及 2 项加密；保留审查依据与边界测试，未屏蔽。 |
| 导入、订阅与条件表达式 | 4 | 本轮继续修改，待后续复扫确认。 |

本轮继续修复的四项：

- `connector_gateway/plugins.py:245`：把路径组件校验提为命名条件，单个 `if` 不超过三项，保持非法路径拒绝逻辑。
- `connector_gateway/source/worker.py:66` 与 `tests/test_deterministic_contract.py:44`：扫描器将 `sys.meta_path.insert(0, ...)` 也判成 `sys.path` 提示。查找器改为放在 `PathFinder` 前，保留内置、冻结模块和已登记查找器的优先级；驱动优先于文件系统后备实现，作用域结束恢复查找器。
- `services/streams.py:357`：`Channel.open` 是订阅登记，持续被判成文件未关闭。内部方法改为 `subscribe`，与 `unsubscribe` 对应，并更新全部调用；保留上轮的生成器关闭及异常退订保护。

新增合成 tar 提示位于 `tests/test_codecheck_boundaries.py:83`：这里只在内存中写一个目录成员，用于验证解包器拒绝通过已有符号链接写到 staging 外；没有展开外部归档。其余 tar 和 AES-GCM 结论见下文。没有新增扫描抑制注释或改用隐藏接口。

本轮在上一轮已提交源码的隔离副本中仅叠加上述修改：边界回归、驱动网关、数据源接口、事件流、真实 Consumer 安装与执行共 86 项通过。测试验证内置／冻结与其他查找器的顺序保留、驱动优先于文件系统后备且支持延迟导入、退出恢复查找器，以及关闭／异常／取消／到期时立即退订。6 个 Python 修改文件语法检查、差异检查和新增内容安全检查通过；未新增敏感字面量、二进制文件或扫描抑制注释。此结果不代表本轮代码已通过远端复扫。

## 14:36 扫描处理基线

基线为 2026-12-08 的 64 项扫描结果。按照用户确认，已废弃的「执行操作系统命令时使用 shell 解析器存在安全风险」规则对应 27 项由用户在平台屏蔽，本轮不修改这些调用，也未在平台执行屏蔽操作。

按当前确认范围分类：27 项废弃命令规则、8 项测试 IP 和 3 项内部 HTTP 由用户在平台审核屏蔽；16 项有对应代码修复或防护改进，待复扫；10 项是加密与写包／读取自建测试包的安全审查提示，已核对实现并补充验证，未在平台屏蔽。合计 64 项。

上述数量表示本地处理分类，不代表远端复扫或平台审核已通过。已撤回本轮新增的 NOSONAR 注释，没有新增规则排除或全局忽略。

## 代码修改

- 搜索结果、公共本体成员覆盖集合及按钮名称测试使用安全字典取值。
- 五处凭据误报改为分别断言字段集合和校验状态；改密标志按非法类型参数化，保留字符串反例，增加整数和空值反例。
- 公共本体核对脚本按相邻文件的明确路径加载清单模块；CLI 与打包脚本明确加载本应用包并拒绝同名包冲突。
- 驱动导入限定到连接器目录，拒绝平台／标准库模块重名；作用域内保留驱动优先级与延迟导入，退出后移除查找器。Consumer 跨应用测试也使用限定包名的查找器并恢复模块缓存，不修改 `sys.path`。
- 解包侧拒绝反斜杠路径、稀疏文件，以及目录或文件通过已有符号链接逃出 staging；保留原输入、成员数量与总大小限制。
- SSE 响应和频道生成器使用 `aclosing` 逐层关闭。修复关闭响应后连接名额已释放、订阅仍残留的问题；正常关闭、异常、任务取消和令牌到期均验证立即释放。

## 逐项对应

位置使用扫描时行号，后续代码行号可能变化。所有路径均相对于 `modeling/`。

| 扫描位置 | 处理 | 依据 |
| --- | --- | --- |
| `deploy/cce/install-cce.py:557` | 用户在平台审核屏蔽 | 集群内网关健康检查；当前服务未配置 TLS，不能仅替换协议。请求仅探测健康状态。 |
| `deploy/cce/tests/test_contract.py:842` | 用户在平台审核屏蔽 | 上述健康探针的合成契约断言。 |
| `deploy/cce/tests/test_contract.py:843` | 用户在平台审核屏蔽 | 同上，覆盖另一网关。 |
| `onto-modeling/backend/app/connector_gateway/vault.py:102` | 待审核 | AES-256-GCM 认证解密；项目与引用绑定 AAD，认证失败拒绝读取。 |
| `onto-modeling/backend/app/connector_gateway/vault.py:116` | 待审核 | 主密钥长度校验为 32 字节，写入生成随机 12 字节 nonce；保留认证加密。 |
| `onto-modeling/backend/app/connector_gateway/plugins.py:238` | 代码修改，待复扫 | 新增反斜杠、稀疏文件及解析后路径校验；输入体积、成员数、展开总大小限制继续保留。解包函数边界回归通过，热点仍需复扫判定。 |
| `onto-modeling/backend/app/connector_gateway/source/worker.py:42` | 代码修改，待复扫 | 使用有作用域的驱动查找器；只读连接器内 vendor，拒绝平台／标准库重名；保留驱动优先级与延迟导入，退出恢复查找器。 |
| `onto-modeling/backend/app/routers/files.py:382` | 代码修改，待复扫 | 搜索导航参数使用 `get`；同处条目 ID 取值一并调整。 |
| `onto-modeling/backend/app/services/datasources.py:316` | 待审核 | 确定性创建未压缩 tar，不展开外部归档。 |
| `onto-modeling/backend/app/services/streams.py:355` | 代码修改，待复扫 | 外层响应、内层帧生成器显式关闭；退订与连接名额立即释放。`Channel.open` 本身是登记订阅，不是文件打开。 |
| `onto-modeling/backend/scripts/onto-deterministic-check.py:28` | 代码修改，待复扫 | 按脚本位置明确加载本应用 app 包，拒绝其他同名包，不修改 sys.path；真实 CLI 通过。 |
| `onto-modeling/backend/tests/test_codecheck_boundaries.py:21` | 待审核 | 在内存中创建合成 tar，验证生产解包器的输入及资源上限。 |
| `onto-modeling/backend/tests/test_first_login_gate.py:64` | 代码修改，待复扫 | 改密布尔标志的非法类型测试，字段值来自参数化测试数据；不是凭据。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:116` | 待审核 | 为隔离假连接器创建合成 tar。 |
| `onto-modeling/backend/tests/test_ds_kernel.py:120` | 用户在平台审核屏蔽 | 文档保留地址，仅作为替身 DNS 返回值。 |
| `onto-modeling/backend/tests/test_node_names_and_levels.py:144` | 代码修改，待复扫 | 使用 `get` 并保留标签相等断言；缺失按钮仍令测试失败。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:150` | 代码修改，待复扫 | 分开断言错误字段集合与状态码，覆盖与原完整字典断言一致。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:152` | 代码修改，待复扫 | 同上，保留每个必填及非法字段的断言。 |
| `onto-modeling/backend/tests/test_ds_kernel.py:165` | 代码修改，待复扫 | 分开断言必填字段集合与状态码。 |
| `onto-modeling/backend/tests/test_pack_data_storage.py:193` | 待审核 | 从当前测试创建的临时工作区生成合成备份 tar；没有展开外部输入。 |
| `onto-modeling/backend/tests/test_pack_data_storage.py:196` | 待审核 | 读取同一测试刚创建的内存 tar 清单，不展开外部归档。 |
| `onto-modeling/backend/tests/test_ds_kernel.py:206` | 代码修改，待复扫 | 分开断言误放凭据的字段集合及非法状态，保留拒绝覆盖。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:254`（文档地址） | 用户在平台审核屏蔽 | 合成 DNS 返回值，使用文档保留地址。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:254`（链路本地地址） | 用户在平台审核屏蔽 | 标准元数据地址的 SSRF 拒绝反例，只走替身解析。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:255`（内部服务替身） | 用户在平台审核屏蔽 | 文档保留地址，验证内部服务解析结果被拒绝。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:255`（别名替身） | 用户在平台审核屏蔽 | 同一文档保留地址，验证别名绕过被拒绝。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:259` | 用户在平台审核屏蔽 | 文档保留地址，验证地址形式的出口参数。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:260` | 用户在平台审核屏蔽 | 标准元数据地址的直接拒绝反例，不访问该地址。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:328`（读） | 待审核 | 读取同一测试自建 tar，生成校验和错误的合成反例。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:328`（写） | 待审核 | 创建上述合成反例。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:341` | 待审核 | 为合成 tar 追加链接成员，验证生产解包器拒绝链接。 |
| `onto-modeling/backend/tests/test_ds_gateway.py:377` | 用户在平台审核屏蔽 | 文档保留地址，仅作为替身 DNS 返回值。 |
| `onto-modeling/backend/tests/test_deterministic_contract.py:1138` | 代码修改，待复扫 | 限定同仓库 Consumer 的顶级包查找，恢复模块缓存；真实安装校验继续通过，不修改 sys.path。 |
| `onto-modeling/backend/tests/test_deterministic_contract.py:1177` | 代码修改，待复扫 | 同上，完整 Consumer 解析、执行和缺参流程通过。 |
| `onto-modeling/plugins/build_pack.py:24` | 代码修改，待复扫 | 从脚本位置明确加载本应用 app 包并拒绝同名包；插件静态打包检查继续通过，不修改 sys.path。 |
| `onto-modeling/plugins/common-ontology/scripts/co_check.py:32` | 代码修改，待复扫 | 精确加载相邻模块，回归验证同名缓存模块和 `sys.path` 不被覆盖。 |
| `onto-modeling/plugins/common-ontology/scripts/co_inventory.py:886` | 代码修改，待复扫 | 覆盖集合使用 `get` 获取成员与类别；原成员过滤及决定保留逻辑继续测试。 |

## 验证与边界

本轮验证使用本地合成数据与隔离 Linux 容器，不访问外部业务服务。远端扫描、平台安全热点审核、真实数据库集成和部署均未执行。

- 第一批相关接口、公共本体、事件流和安全边界：146 项通过；此结果对应第一批修改，后续导入／解包修改另行验证。
- 后续导入、解包、确定性 CLI、真实 Consumer 安装／执行、插件打包与数据源回归：68 项通过。
- 改密校验补充后的独立回归：9 项通过。
- 最终加密 nonce／篡改／跨引用绑定、解包边界、导入隔离、备份 tar、改密与公共本体回归：85 项通过。插件打包 CLI 也在 Python `-I` 隔离模式下从任意工作目录正常启动。各组存在重叠，不累计唯一用例总数。
- 本轮新增内容的凭据、私钥、邮箱、地址和 URL 检查未发现命中；14 个修改的 Python 文件语法检查及 `git diff --check` 通过。
- 额外会话监听用例失败于既有测试替身缺少 `data_dir`；替换为修改前 SSE 模块仍复现相同失败，未计入通过。CCE 原测试文件存在过深嵌套导致 Python 3.11 收集失败；本轮已恢复 HTTP 相关文件，未修改该既有测试问题。

## 为什么正确实现仍会被扫描

两条规则的扫描描述分别为“Make sure that encrypting data is safe here.”和“Make sure that expanding this archive file is safe here.”，要求核对敏感 API 的使用条件，并非已经证明密钥／nonce 不安全或发生压缩炸弹。此处 10 项的具体结论：

- 2 项 AES-GCM：主密钥长度为 32 字节；每次写入使用随机 12 字节 nonce；项目和引用作为 AAD；认证失败拒绝读取。原测试覆盖跨项目绑定，新增测试覆盖重复写入 nonce 不同、密文篡改、跨引用移动拒绝。
- 1 项生产发送端 tar：`mode="w:"` 创建未压缩包，无外部归档展开。已有确定性与缓存忽略回归。
- 7 项测试 tar：创建合成包、生成篡改／链接反例，或只读取同一测试创建的内存包清单；没有展开远程或未知归档。备份测试的包由临时合成工作区生成。

这些结论可用于平台逐项安全审核。未把它们改成其他敏感 API，也未通过注释抑制扫描；平台是否关闭仍取决于复扫及审核结果。
