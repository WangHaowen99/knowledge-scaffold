---
resource: script
key: makeup_balance
title: 核对补水量平衡
description: 核对补水量平衡（合成示例脚本）
bound_operation: 补水量核算
runtime: python
entrypoint: makeup_balance.py
timeout_seconds: 10
data_access: none
uses:
  objects: [补水泵, 补水箱]
---

# 用途

供操作「补水量核算」调用，比较补水量合计与补水箱同期液位下降折算的水量，相对偏差超过 5% 时要查明原因。只做计算，不读数据源，不访问网络；所需数值由调用方先查好再传入。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| makeup_total | --makeup-total | number | 是 | 补水量合计，m³：补水泵.小时补水量在统计时段内各泵各小时读数相加 |
| tank_volume | --tank-volume | number | 是 | 补水箱.容积，m³ |
| level_start | --level-start | number | 是 | 统计时段开始时的补水箱.液位，占有效容积的 % |
| level_end | --level-end | number | 是 | 统计时段结束时的补水箱.液位，占有效容积的 % |

# 输出

stdout 是一个 JSON 对象：

| 输出 key | 中文名 | 类型 | 说明 |
| --- | --- | --- | --- |
| makeup | 补水量 | number | 补水量合计，m³ |
| tank_drop | 液位下降水量 | number | （起始液位 − 结束液位）÷ 100 × 容积，m³ |
| balance_gap | 平衡偏差 | number | 补水量与液位下降水量之差占补水量的比例，0.05 即 5% |
| balanced | 平衡 | boolean | 偏差是否不超过 tolerance |
| tolerance | 允许偏差 | number | 0.05 |

# 出处

- `file:resource/others/失水补水管理规定.docx#p:2` 各站应每日核算补水量，并与补水箱液位变化核对，偏差超过 5% 时查明原因。
