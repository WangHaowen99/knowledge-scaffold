---
resource: script
key: makeup_balance
title: 核对补水量平衡
description: 核对补水量平衡（合成示例脚本）
bound_operation: 补水量核算
runtime: python
entrypoint: makeup_balance.py
timeout_seconds: 10
uses:
  objects: [补水泵, 补水箱]
---

# 用途

供操作「补水量核算」调用，核对补水量平衡。只读本体包和数据网关，不访问网络。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| station | --station | string | 是 | 站号 |
| day | --day | string | 是 | 日期 |

# 出处

- `file:resource/others/失水补水管理规定.docx#p:2` 各站应每日核算补水量，并与补水箱液位变化核对，偏差超过 5% 时查明原因。
