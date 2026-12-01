---
resource: script
key: calc_loss_rate
title: 计算失水率
description: 计算失水率（合成示例脚本）
bound_operation: 失水率计算
runtime: python
entrypoint: calc_loss_rate.py
timeout_seconds: 10
data_access: none
uses:
  objects: [补水泵, 一次网]
---

# 用途

供操作「失水率计算」调用，用补水量合计和循环水量合计算出失水率，是否超限由操作按规则「失水率超限上报」「泄漏查漏启动」判断。只做计算，不读数据源，不访问网络；所需数值由调用方先查好再传入。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| makeup_total | --makeup-total | number | 是 | 补水量合计，m³：补水泵.小时补水量在统计时段内各泵各小时读数相加 |
| circulation_total | --circulation-total | number | 是 | 循环水量合计，m³：一次网.循环水量在同一时段内各小时读数相加 |

# 输出

stdout 是一个 JSON 对象：

| 输出 key | 中文名 | 类型 | 说明 |
| --- | --- | --- | --- |
| loss_rate | 失水率 | number | 补水量合计 ÷ 循环水量合计 × 100，单位 %，保留两位 |

# 出处

- `file:resource/others/一次网运行调度规程（2025 修订）.pdf#p:12` 失水率按小时补水量与循环水量之比计算。
