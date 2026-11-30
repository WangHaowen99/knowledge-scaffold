---
resource: script
key: pump_start_count
title: 统计补水泵启停频次
description: 统计补水泵启停频次（合成示例脚本）
bound_operation: 补水泵切换
runtime: python
entrypoint: pump_start_count.py
timeout_seconds: 10
uses:
  objects: [补水泵]
---

# 用途

供操作「补水泵切换」调用，统计补水泵启停频次。只读本体包和数据网关，不访问网络。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| station | --station | string | 是 | 站号 |
| day | --day | string | 是 | 日期 |

# 出处

- `file:resource/others/补水泵运行维护手册.pdf#p:7` 补水泵每小时启停超过 6 次时，应检查定压控制参数。
