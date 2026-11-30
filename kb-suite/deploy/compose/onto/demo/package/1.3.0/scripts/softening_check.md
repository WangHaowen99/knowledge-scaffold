---
resource: script
key: softening_check
title: 判断软化水是否再生
description: 判断软化水是否再生（合成示例脚本）
bound_operation: 软化水制备
runtime: python
entrypoint: softening_check.py
timeout_seconds: 10
uses:
  objects: [软化水设备]
---

# 用途

供操作「软化水制备」调用，判断软化水是否再生。只读本体包和数据网关，不访问网络。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| device | --device | string | 是 | 设备编号 |

# 出处

- `file:resource/others/软化水设备操作手册.pdf#p:4` 出水硬度不得超过 0.03 mmol/L。
