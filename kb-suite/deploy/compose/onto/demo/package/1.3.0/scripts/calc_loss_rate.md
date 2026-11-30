---
resource: script
key: calc_loss_rate
title: 计算失水率
description: 计算失水率（合成示例脚本）
bound_operation: 失水率计算
runtime: python
entrypoint: calc_loss_rate.py
timeout_seconds: 10
uses:
  objects: [补水泵, 一次网]
---

# 用途

供操作「失水率计算」调用，计算失水率。只读本体包和数据网关，不访问网络。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| station | --station | string | 是 | 站号 |
| day | --day | string | 是 | 日期 |

# 出处

- `file:resource/others/一次网运行调度规程（2025 修订）.pdf#p:12` 失水率按小时补水量与循环水量之比计算。
