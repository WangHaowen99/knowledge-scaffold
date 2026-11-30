---
resource: script
key: pressure_setpoint
title: 校核定压点设定值
description: 校核定压点设定值（合成示例脚本）
bound_operation: 定压点压力调整
runtime: python
entrypoint: pressure_setpoint.py
timeout_seconds: 10
uses:
  objects: [定压点]
---

# 用途

供操作「定压点压力调整」调用，校核定压点设定值。只读本体包和数据网关，不访问网络。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| point | --point | string | 是 | 定压点编号 |
| target | --target | number | 是 | 目标压力 MPa |

# 出处

- `file:resource/others/定压补水系统运行规程.pdf#p:6` 每次调整幅度不超过 0.02 MPa。
