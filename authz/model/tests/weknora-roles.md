# WeKnora v0.9.0 角色对照

| WeKnora | 平台角色 ID | 显示名 | 授权范围及权限点 |
|---|---|---|---|
| 工作空间 `owner` | `owner` | 所有者 | 空间。所有 `space.*` 和 `kb.*` |
| 工作空间 `admin` | `wk_admin` | 管理员 | 空间。`space.meta`、`space.asset.create`、所有 `kb.*` |
| 工作空间 `contributor` | `wk_editor` | 编辑 | 空间。`space.meta`、`space.asset.create`、`kb.meta`、`kb.retrieve`、`kb.view`、`kb.export` |
| 工作空间 `viewer` | `wk_visitor` | 访客 | 空间。`space.meta`、`kb.meta`、`kb.retrieve`、`kb.view` |
| 编辑及以上创建自己的库 | `wk_creator` | 创建者 | 库。`kb.meta`、`kb.write`、`kb.configure`、`kb.delete`、`kb.grant`。读权来自空间角色 |
| 库共享 `viewer`、共享智能体可见库 | `wk_share_viewer` | 只读 | 库或空间。`kb.meta`、`kb.retrieve`、`kb.view`。授在空间时另有 `space.meta` |
| 库共享 `editor` | `wk_share_editor` | 编辑 | 库。`kb.meta`、`kb.retrieve`、`kb.view`、`kb.export`、`kb.write` |
| 库共享 `admin` | `wk_share_admin` | 管理员 | 库。`wk_share_editor` 的全部权限点，加 `kb.configure` |

工作空间与库共享中的“管理员”“编辑”分别使用独立角色 ID。共享管理员可修改库配置。跨空间更改存储绑定等字段级限制由 WeKnora 原生处理。

API 密钥和共享智能体的调用留在 WeKnora。平台只同步共享智能体给全部成员组带来的库读权。平台列表可包含有权限的临时库，WeKnora 的原生库列表隐藏临时库。写入和管理接口继续走 WeKnora 原生鉴权。
