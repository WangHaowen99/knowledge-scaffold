---
resource: script
key: repair_dispatch
title: 报修派单
description: 报修派单（合成示例脚本）
bound_operation: 用户报修处理
runtime: python
entrypoint: repair_dispatch.py
timeout_seconds: 10
uses:
  objects: [用户, 片区]
---

# 用途

供操作「用户报修处理」调用，报修派单。只读本体包和数据网关，不访问网络。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- | --- |
| user | --user | string | 是 | 户号 |

# 出处

- `file:resource/others/用户室温保障办法.docx#p:4` 报修应在 2 小时内响应。
