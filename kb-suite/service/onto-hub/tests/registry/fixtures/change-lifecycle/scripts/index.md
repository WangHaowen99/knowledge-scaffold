---
resource: script_index
key: scripts
title: 脚本目录
---

# 脚本目录

| script key | 标题 | 绑定操作 | 参数摘要 |
| --- | --- | --- | --- |
| dataset_reader | [按截止读取离线合成记录](dataset_reader.md) | operation:业务数据查询 | cutoff、table/filter或sql/tables，可选分页。 |

脚本不连接网络或外部数据源，不写入业务数据。知识包运行时只需要本目录中的查询脚本和离线夹具。
