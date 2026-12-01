---
resource: script
key: pressure_setpoint
title: 校核定压点设定值
description: 校核定压点设定值（合成示例脚本）
bound_operation: 定压点压力调整
runtime: python
entrypoint: pressure_setpoint.py
timeout_seconds: 10
data_access: none
uses:
  objects: [定压点]
---

# 用途

供操作「定压点压力调整」调用，校核新设定值：每次调整幅度不超过 0.02 MPa，超出时按 0.02 MPa 截断。只做计算，不读数据源，不访问网络；所需数值由调用方先查好再传入。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| current | --current | number | 是 | 定压点.设定压力的当前值，MPa |
| target | --target | number | 是 | 目标压力，MPa |

# 输出

stdout 是一个 JSON 对象：

| 输出 key | 中文名 | 类型 | 说明 |
| --- | --- | --- | --- |
| setpoint | 新设定值 | number | 本次调整后的设定压力，MPa |
| step | 调整幅度 | number | 新设定值 − 当前值，MPa |
| clipped | 已截断 | boolean | 目标与当前值之差是否超过 max_step |
| max_step | 单次上限 | number | 0.02，MPa |

# 出处

- `file:resource/others/定压补水系统运行规程.pdf#p:6` 每次调整幅度不超过 0.02 MPa。
