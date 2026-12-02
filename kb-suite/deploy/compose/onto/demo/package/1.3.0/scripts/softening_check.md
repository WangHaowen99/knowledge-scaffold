---
resource: script
key: softening_check
title: 判断软化水是否再生
description: 判断软化水是否再生（合成示例脚本）
bound_operation: 软化水制备
runtime: python
entrypoint: softening_check.py
timeout_seconds: 10
data_access: none
uses:
  objects: [软化水设备]
---

# 用途

供操作「软化水制备」调用，判断出水硬度是否合格，超过 0.03 mmol/L 时要再生。只做计算，不读数据源，不访问网络；所需数值由调用方先查好再传入。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| hardness | --hardness | number | 是 | 软化水设备.出水硬度的最新化验值，mmol/L |

# 输出

stdout 是一个 JSON 对象：

| 输出 key | 中文名 | 类型 | 说明 |
| --- | --- | --- | --- |
| hardness | 出水硬度 | number | 传入的出水硬度，mmol/L |
| hardness_ok | 硬度合格 | boolean | 出水硬度是否不超过 limit |
| regenerate | 需要再生 | boolean | 出水硬度是否超过 limit |
| limit | 硬度上限 | number | 0.03，mmol/L |

# 出处

- `file:resource/others/软化水设备操作手册.pdf#p:4` 出水硬度不得超过 0.03 mmol/L。
