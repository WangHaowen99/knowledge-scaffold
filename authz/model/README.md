# 阶段 A：OpenFGA 授权模型

- `model.fga`：OpenFGA schema 1.1；定义空间、库、智能体及主体关系。
- `roles.yaml`：权限点类别、依赖、可授权层级、写入/判定关系和角色清单。展开角色时忽略不适用于授权资源的权限点。
- `tests/weknora-mapping.fga.yaml`：合成的 WeKnora v0.9.0 授权元组与检查；`tests/cases.md` 是实例对照表。

## 运行测试

在仓库根目录运行（验证版本：OpenFGA CLI v0.9.0）：

```sh
docker run --rm --network none -v "$PWD/authz/model:/m:ro" -w /m \
  openfga/cli model test --allow-external-files --tests tests/weknora-mapping.fga.yaml
```

`--allow-external-files` 允许测试引用父目录中的 `model.fga`；仅用于可信的测试文件。测试使用容器内临时存储。

## ID 与授权

- 对象：`space:wk_t<T>`、`kb:wk_<K>`；以 `space` 关系连接库和所属空间（同步方保证只有一个父空间）。
- WeKnora 同步的外部主体逻辑 ID 为 `user:ext:wk/<U>` 和 `group:ext:wk/t<T>/<tier>`。
- 每个工作空间的 `owner`、`admin`、`editor`、`visitor` 组各持一条空间授权，角色依次为 `owner`、`wk_admin`、`wk_editor`、`wk_visitor`。活跃成员只直接加入自己的角色组。`all` 组合四个组，`contrib` 组合前三个。仍为编辑及以上的创建者另获库上的 `wk_creator`。
- 库共享使用 `group:ext:wk/o<O>/s<S>/<tier>`（`viewer`、`editor`、`admin`），按共享空间 O 和来源工作空间 S 分组并排除来源 S。只读级组纳入接收空间的 `all`，编辑、管理员级组按共享空间成员等级纳入 `contrib`。共享权限对应 `wk_share_viewer`、`wk_share_editor`、`wk_share_admin`，只有达到该等级的共享才授予相应角色。
- `group:ext:wk/o<O>/viewer` 汇集共享空间全部成员。共享智能体只为该组带来 `wk_share_viewer`：`selected` 授在来源空间内仍存在的选中库上，`all` 授在来源空间上。该角色授在空间上时也包含 `space.meta`。
- 工作空间和共享空间组的显示名采用来源名称。名称为空或只读账号缺少名称列权限时使用来源 ID。
- 权限服务对外接口使用逻辑前缀 `ext:wk/`。只在 OpenFGA 边界编解码：写入元组或向引擎发起 Check、ListObjects 等查询时，将 ID 中的 `:` 编成 `%3A`（如 `user:ext%3Awk/u_demo`）；读取引擎结果时解码回逻辑 ID。保留 OpenFGA 的 `type:` 和 `#relation` 分隔符。
- 每次授权创建独立的 `role_assignment:<id>#assignee`，按 `roles.yaml` 对目标对象写入各权限关系。同名的 `space.*` 和 `kb.*` 各自独立：`kb.meta/configure/grant/delete` 授在空间上时使用 `p_kb_*`，直接授在库上时仍用 `p_*`。`kb.export` 合并两层导出授予后再检查库的 `view`。

## 阶段 A 边界

- R-30 尚未定案；先支持分级组需要的组嵌套。阶段 A 不定义文件夹、文档、密级，`owner` 按普通角色展开，无独立所有权关系。
- API 密钥和共享智能体的调用留在 WeKnora。平台只同步共享智能体给成员带来的库读权。
- 通用的 `agent` 类型和 `not_expired` 条件仍可用于平台 Agent 和临时授权。带条件的 `assignee` 以可信的 `current_time` 判定，等于 `expires_at` 时有效。
- 经共享智能体获得 `wk_share_viewer` 的库可查看和检索，并出现在 `ListObjects(kb, retrieve)` 结果中。单凭该角色无法导出。

## 阶段 A 不判定的写和管理操作

下列操作在阶段 A 不由权限服务判定，仍走 WeKnora 原生鉴权。模型里的相关权限点和测试继续用于验证角色展开；是否接管、如何映射留到阶段 B 决定。

| 操作 | 原生行为与阶段 A 模型的差异 | WeKnora v0.9.0 源码 |
|---|---|---|
| admin 级共享修改库设置 | `wk_share_admin` 有 `kb.configure`。存储绑定等字段级限制由 WeKnora 原生处理。 | `internal/handler/initialization.go:459–474`、`internal/handler/knowledgebase.go:917–933,1384–1388` |
