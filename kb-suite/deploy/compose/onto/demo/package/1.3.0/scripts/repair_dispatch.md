---
resource: script
key: repair_dispatch
title: 报修派单
description: 报修派单（合成示例脚本）
bound_operation: 用户报修处理
runtime: python
entrypoint: repair_dispatch.py
timeout_seconds: 10
data_access: none
uses:
  objects: [用户, 片区]
---

# 用途

供操作「用户报修处理」调用，把报修派给负责用户所在片区的运行班组，要求 2 小时内响应。只做计算，不读数据源，不访问网络；所需数值由调用方先查好再传入。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| user | --user | string | 是 | 用户.户号 |
| district | --district | string | 是 | 包含该用户的片区的片区名称 |
| team | --team | string | 是 | 运行班组.班组名称，取负责片区等于该片区的班组 |
| issue | --issue | string | 是 | 问题描述 |

# 输出

stdout 是一个 JSON 对象：

| 输出 key | 中文名 | 类型 | 说明 |
| --- | --- | --- | --- |
| ticket | 工单 | object | user、district、team、issue 和 respond_within_hours（2，小时） |

# 出处

- `file:resource/others/用户室温保障办法.docx#p:4` 报修应在 2 小时内响应。
