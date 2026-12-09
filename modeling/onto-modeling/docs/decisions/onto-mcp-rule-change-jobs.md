# MCP 规则异步修改与恢复

## 背景

同步规则修改需要等待项目锁、校验和 Git 提交，调用端无法在等待期间查询进度。
只把执行移入线程池不足以保证可靠性：进程可能在文件写入、Git 提交或回执保存之间退出。

## 决策

在项目 Change MCP 端点增加两个工具，均要求 `ontology.change.apply`：

- `submit_ontology_rule_change`：传入 `request_id`、`change_tool`、`change_arguments`。
  只接受 `create_ontology_rule`、`update_ontology_rule`、`delete_ontology_rule`，
  内层参数遵循原工具 Schema，包含 `expected_revision`。
- `get_ontology_rule_change_status`：传入 `job_id`，只允许原项目、原 Token 查询。

Job 原子落盘后即受理，返回任务 ID；派发暂时失败由请求重放、启动恢复及周期维护补偿。
状态为 `queued/running/committed/failed`；`recovering` 是 running 下的阶段。
六阶段依次为鉴权、等待项目锁、读取快照、校验、写入、提交，进度 current/6 单调递增，
表示完成的协议步骤数，不是耗时百分比。成功回执包含资源定位、前后 revision、修改路径和 commit。

任务身份绑定项目、Token 和 request_id，同一身份不同参数返回冲突。
默认最多 32 个活动任务、单 Token 4 个、单项目 8 个，4 个 worker，项目锁等待上限 120 秒。
任务执行与恢复均重新检查权限、编辑占用和业务条件；原同步工具继续保留。

写入前持久化意图、前镜像和预期摘要。恢复先对账 Git Trailer、目标路径及正文摘要，
只有确认没有提交才允许回滚；无法核验时保留工作区并等待恢复。回滚保留用户新草稿及后来
已被其他提交接纳的内容，派生索引按最终规则集合恢复。Git 已提交但真实暂存区未收尾时，
独立收尾日志由启动及周期维护处理，同时覆盖没有 ChangeTx 意图的兼容提交入口。

完整终态 Job 默认保留 30 天，此后转为不含正文的最小幂等墓碑；复用旧 request_id 明确拒绝。
Job 和恢复日志位于服务数据目录，部署和恢复时应保留这些数据，不能只备份项目 Git。
提交意图限制 512 KiB；状态不返回规则正文，错误详情限制深度、条目数及字符串长度。
客户端需要正文时通过原读取工具获取。

## 替代方案

- 仅由客户端把同步请求放到后台：能解除界面阻塞，但不能查询服务端阶段及恢复结果。
- 无持久化的后台线程：进程退出后丢任务，提交响应丢失时无法安全重试。
- 引入外部消息队列：增加部署组件，当前采用文件持久化与跨进程锁复用现有架构。

## 影响与边界

调用端需保存 project_id、request_id、job_id，解除整页 loading，按 poll_after_ms 轮询；
网络失败使用有上限的退避，提交响应丢失则以相同请求身份和参数重放。
committed 后重新读取规则与 revision。Token 失效需要重新授权，不能跨 Token 查询旧任务。
本期不包含客户页面改造、取消接口、状态推送或完成时间预测。
目标环境仍需验证提交 P95 不超过 1 秒、查询 P95 不超过 500 毫秒及客户端刷新恢复。

## 验证

`test_onto_mcp_change_jobs.py` 覆盖协议、幂等、权限、锁与恢复；
`test_rule_recovery_consistency.py` 覆盖源文件、Git 历史、真实暂存区及后续提交的一致性；
`test_writepath.py`、`test_workspace.py`、`test_studio_and_settings.py` 覆盖共享模块兼容。
测试使用合成数据；真实部署的接口联调与性能压测需单独记录，不能用单元测试替代。
