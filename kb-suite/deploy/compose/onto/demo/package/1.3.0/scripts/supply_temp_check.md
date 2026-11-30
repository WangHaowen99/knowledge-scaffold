---
resource: script
key: supply_temp_check
title: 二次网目标供水温度
description: 二次网目标供水温度（合成示例脚本）
bound_operation: 二次网温度调节
runtime: python
entrypoint: supply_temp_check.py
timeout_seconds: 10
uses:
  objects: [二次网, 温度传感器]
---

# 用途

供操作「二次网温度调节」调用，二次网目标供水温度。只读本体包和数据网关，不访问网络。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| station | --station | string | 是 | 站号 |
| outdoor | --outdoor | number | 是 | 室外温度 ℃ |

# 出处

- `file:resource/others/二次网运行调节规程.pdf#p:5` 二次网供水温度按室外温度曲线调节，每 2 小时校核一次。
