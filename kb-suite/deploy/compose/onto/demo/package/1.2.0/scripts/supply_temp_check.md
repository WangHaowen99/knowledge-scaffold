---
resource: script
key: supply_temp_check
title: 二次网目标供水温度
description: 二次网目标供水温度（合成示例脚本）
bound_operation: 二次网温度调节
runtime: python
entrypoint: supply_temp_check.py
timeout_seconds: 10
data_access: none
uses:
  objects: [二次网, 温度传感器]
---

# 用途

供操作「二次网温度调节」调用，按室外温度曲线算出二次网目标供水温度，并给出当前供水温度的偏差。只做计算，不读数据源，不访问网络；所需数值由调用方先查好再传入。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| outdoor | --outdoor | number | 是 | 室外温度，℃ |
| current_supply | --current-supply | number | 是 | 二次网.供水温度的最新值，℃ |

# 输出

stdout 是一个 JSON 对象：

| 输出 key | 中文名 | 类型 | 说明 |
| --- | --- | --- | --- |
| supply_target | 目标供水温度 | number | 室外温度曲线插值，两端之外取端点值，℃ |
| deviation | 偏差 | number | 当前供水温度 − 目标供水温度，℃ |

# 出处

- `file:resource/others/二次网运行调节规程.pdf#p:5` 二次网供水温度按室外温度曲线调节，每 2 小时校核一次。
