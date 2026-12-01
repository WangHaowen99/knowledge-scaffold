# WeKnora v0.9.0 实例对照表

全部数据为合成。列名省略库 ID 的 `kb:wk_` 前缀。表中是第一组测试的**映射等级**：查看＝仅 `meta` + `view`；读＝`meta` + `retrieve` + `view`（下载资格单独判断）；编辑＝增加 `export` 和 `write`；全部库权限＝库的全部权限点。空间管理员可配置、删除、共享本空间所有库。创建者的写与管理权限来自 `wk_creator`，读和下载来自空间角色。

| 用户 | `l_chen` | `l_du` | `l_lapsed` | `s_demo` | `f_shared` | `f_admin` | `f_selected` | `f_all` | 规则与源码位置 |
|---|---|---|---|---|---|---|---|---|---|
| `u_chen` 小陈 | 全部库权限 | 读 | 读 | 无 | 编辑 | 无 | 读 | 无 | 贡献者本人创建可写、其余自有库可下载：`internal/application/access/ownership.go:39–74`、`internal/router/routes_knowledge.go:146`；G 取 editor，H 无成员资格：`internal/application/service/kbshare.go:481–515`；selected：`internal/application/service/agent_share.go:567–580`。 |
| `u_li` 小李 | 读 | 读 | 读 | 无 | 读 | 无 | 读 | 无 | 同空间可读但不可下载、降级后不再获创建者写权：`internal/application/access/knowledgebase.go:117–119`、`internal/router/routes_knowledge.go:146`、`internal/application/access/ownership.go:69–73`；共享封顶 viewer：`internal/application/service/kbshare.go:65–74`；selected：`internal/application/service/agent_share.go:567–580`。 |
| `u_zhou` 老周 | 全部库权限 | 所有者 | 全部库权限 | 无 | 编辑 | 无 | 读 | 无 | 本空间 owner 超过写守卫：`internal/router/rbac.go:449–450`、`internal/application/access/ownership.go:49–52`；共享取低再取最高：`internal/application/service/kbshare.go:481–515`；selected：`internal/application/service/agent_share.go:567–580`。 |
| `u_du` 阿杜 | 全部库权限 | 全部库权限 | 全部库权限 | 无 | 编辑 | 无 | 读 | 无 | 本空间管理员可写、删、共享所有自有库：`internal/router/rbac.go:449–450`、`internal/application/access/ownership.go:49–73`；G/H：`internal/application/service/kbshare.go:481–515`；selected：`internal/application/service/agent_share.go:567–580`。 |
| `u_wang` 小王 | 无 | 无 | 无 | 全部库权限 | 读 | 编辑 | 读 | 无 | G 的租户角色、H 的共享权限各自限制 `f_shared`；`f_admin` 受 H editor 限制：`internal/application/service/kbshare.go:481–515`。隐藏后仍可通过 selected 查看和检索：`internal/application/service/agent_share.go:365–380,567–580`、`internal/router/routes_knowledge.go:258–261`。创建者资格：`internal/application/access/ownership.go:39–74`。 |
| `u_sun` 小孙 | 无 | 无 | 无 | 读 | 读 | 读 | 读 | 无 | 自有库可读：`internal/application/access/knowledgebase.go:117–119`；H 虽是 editor，空间 viewer 仍封顶：`internal/application/service/kbshare.go:65–74`；selected：`internal/application/service/agent_share.go:567–580`。 |
| `u_zhao` 小赵 | 无 | 无 | 无 | 无 | 全部库权限 | 所有者 | 全部库权限 | 所有者 | 本空间 owner：`internal/application/access/knowledgebase.go:117–119`、`internal/application/access/ownership.go:49–52`；L 退出 H 后共享失效：`internal/application/service/kbshare.go:490–498`。 |
| `u_qian` 小钱 | 无 | 无 | 无 | 无 | 读 | 读 | 读 | 读 | 本空间贡献者可下载和建库，非创建者不能通过本地写守卫；库共享分级组排除来源 F，不叠加共享写权：`internal/router/routes_knowledge.go:73–78,146,231`、`internal/application/access/ownership.go:39–74`、`internal/application/access/knowledgebase.go:117–125`。 |
| `u_invited` 受邀者 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 非 active，不展开成员元组：`internal/middleware/auth.go:803–809`、`internal/types/tenant_member.go:67–72`。 |

- S 在 G 升为 editor 后，只把 S 的 `contrib#member` 加入 G 中来源为 L、F 的两个 editor 组（`o1/s1/editor`、`o1/s3/editor`），角色授权元组不变。小王的 `f_shared` 从读变编辑（G editor 高于 H viewer），小孙仍为读。依据：`internal/application/service/kbshare.go:65–74,481–515`。
- 单独将 S 在 H 升为 admin 后，小王对 `f_admin` 获得 `wk_share_admin`，可配置但不能删除或转授。部分字段仍由原生接口限制：`internal/handler/initialization.go:459–474`、`internal/handler/knowledgebase.go:917–933,1384–1388`。
- `selected` 让 L、S 的活跃成员可查看和检索 `f_selected`。加入 `all` 后，F 的全部自有库进入这些用户的检索列表。仅凭共享智能体带来的只读授权无法导出或写入。依据为 `internal/types/shared_agent_access.go:13–35,48–59`、`internal/application/service/agent_share.go:567–580`、`internal/application/access/knowledgebase.go:127–153`、`internal/router/routes_knowledge.go:258–261`。
- 通用模型用例验证带 `not_expired` 的临时 Agent 授权在到期前及恰好到期时允许检索，到期后拒绝检索。
- 下载原文：L 的贡献者、admin、owner 可下载本空间各库，S/F 同理；跨空间要有编辑级共享且用户至少是 contributor，租户 viewer 不可下载。依据：`internal/router/routes_knowledge.go:78,146`、`internal/router/rbac.go:568–577,599–607`。
