---
resource: script
key: pump_start_count
title: 统计补水泵启停频次
description: 统计补水泵启停频次（合成示例脚本）
bound_operation: 补水泵切换
runtime: python
entrypoint: pump_start_count.py
timeout_seconds: 10
data_access: none
uses:
  objects: [补水泵]
---

# 用途

供操作「补水泵切换」调用，算出补水泵启停频次，超过每小时 6 次时建议切换备用泵。只做计算，不读数据源，不访问网络；所需数值由调用方先查好再传入。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| starts | --starts | integer | 是 | 当日启动次数：补水泵.运行状态由「停止」变为「运行」的次数 |
| run_hours | --run-hours | number | 是 | 当日运行小时：补水泵.运行状态为「运行」的累计时长，h |

# 输出

stdout 是一个 JSON 对象：

| 输出 key | 中文名 | 类型 | 说明 |
| --- | --- | --- | --- |
| start_rate | 启停频次 | number | 启动次数 ÷ 运行小时（不足 1 小时按 1 小时），次/小时，保留一位 |
| switch | 是否切换 | boolean | 启停频次是否超过 limit |
| reason | 原因 | string | 需要切换时说明频次，不需要时为空 |
| limit | 频次上限 | number | 6，次/小时 |

# 出处

- `file:resource/others/补水泵运行维护手册.pdf#p:7` 补水泵每小时启停超过 6 次时，应检查定压控制参数。
