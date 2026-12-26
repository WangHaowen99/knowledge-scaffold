# 对象覆盖证据恢复前置

对象提取命令在执行旧来源守卫或提取步骤前，先运行 `python3 .claude/scripts/object_coverage.py status`。
参数为「恢复覆盖」，或 `next_action` 为 `recover` / `repair_coverage` 时使用本流程；其他情况继续原命令。
schema 模式及无候选沿用原路径，不伪造报告验收或扩大本轮来源范围。

在当前助手变更集/命令工作区处理，不切换主线，不恢复旧运行态或旧 Git 版本。
按 `.claude/STEP0_TEMPLATE.md` 执行 `state_helper.py begin extract-object source --knowledge objects`；
若仅因资料待验收未取得命令锁，可 `state_helper.py acquire extract-object source`，因为待验收是本流程的输入。
其他命令占用时等待，不越过互斥；已持有本命令锁则不重复 begin。然后运行：

```bash
python3 .claude/scripts/object_coverage.py recover
```

- 先按当前项目检查器核验报告，再核对既有对象映射和用户范围决定；不信任旧完成标记、旧回执或旧 revision。
- 旧条目缺少候选身份时，只有重验后来源指纹一致，才能继续逐项核对旧关系；若来源已变化，
  仅唯一同名有效对象可独立重新匹配。无法确认的异名、多对一或排除关系保留在账本 `previous_mapping`，
  状态为 `mapping_pending` / `repair_coverage`，不是确认缺少对象。只读核对历史报告与账本后，
  用 `resolve` / `exclude` 显式确认；重复 `recover` / `sync` 不会自动消除这类阻塞。
- `complete=true`：已有候选已覆盖，不派发提取/覆盖生成子任务，不改对象。按现有变更集收尾保存覆盖账本，释放命令锁后退出原命令。
- `next_action=recover` / `repair_coverage` 或退出码 2：按 `source_hint` / `reason` 说明来源、格式或证据阻塞；保留产物和账本，释放命令锁后退出。不能删除账本、改 revision 或伪造验收来绕过，也不循环提取；修正输入后重跑。
- `next_action=extract_missing`：当前报告已验收，pending 才是确认待处理项。显式「恢复覆盖」模式列出缺项并收尾退出；普通对象命令继续增量提取，只补缺项，保留已有对象。异名、多对一或同名歧义需明确 `resolve`；排除必须使用仍有效的用户范围决定。
- 无账本只自动匹配唯一同名且有有效属性的对象。旧格式、损坏账本、原始资料缺失不能默认为无候选或已完成。
  合法空候选表保留无候选路径；表头、分隔行及数据列数不匹配时须先修复报告，不能静默忽略。
- CLI 不提交 Git；相同输入重复恢复不重复写相同证据。`--expected-revision` 可防过期来源版本。
  `unverified` 是证据待核验项，`missing` 是核验后待处理项，不能混称“缺少对象”。
- 用户只选流程图或明确绕过报告，仅改变本轮使用来源，不豁免全局未验收报告候选；摘要分别说明本轮产物和全局覆盖阻塞。

结束时 `python3 .claude/scripts/state_helper.py release extract-object`。账本随当前变更集走，派生回执沿用现有收集机制。
