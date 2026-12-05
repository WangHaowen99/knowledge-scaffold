# kb-suite

知识服务（kb-service，部分移植自 WeKnora）、知识网关（kb-gateway）与 JiuwenSwarm 集成件：

- `contracts/knowledge-provider/v1/`：知识后端统一接口集（每个基础后端实现，kb-gateway 调用）
- `contracts/swarm-trust/v1/`：多人共用时「替谁办事、能做什么」的约定（身份断言、委托令牌、代理入口、治理接口）
- `contracts/ontology-package/v1/`、`ontology-agent/v1/`、`ontology-data/v1/`、`modeling-agent/v1/`、`consumer-agent/v1/`：本体包智能体（建模、消费）的登记表、运行、数据服务和两个适配服务的接口
- `service/`：后端服务
  - `kb-gateway/`：对外的唯一知识接口——知识库页的管理接口、DA 工具接口、MCP，按知识库路由到各个知识后端；可信层打开时按委托令牌和知识库权限判定
  - `kb-auth/`：登录服务，给 edge 签发身份断言（只在可信层打开时部署）
  - `kb-service/`：默认的知识后端，负责入库、检索、Wiki、问题生成等
  - `weknora-adapter/`：把 WeKnora 接成知识后端（ID 前缀 `wk_`）
  - `da-kb-adapter/`：把 DA 知识管线（平台知识服务，提供 DeepAnalyze 的 `/api/knowledge/*`）接成知识后端（部署时 ID 前缀 `dap_`）
  - `ojw-knora-adapter/`：把 OJW-Knora 接成知识后端（部署时 ID 前缀 `ojw_`）
  - `provider-kit/`：适配服务共用的鉴权、ID 前缀和错误格式
  - `lf-service/`：把 agent-solution 的 Loop Forest 包成 DA 兼容的 HTTP 服务
  - `onto-hub/`：本体包服务——本体包登记表，建模、消费两个智能体的运行编排、卡片和证据
  - `onto-data/`：数据服务——连接器、映射、试查，以及消费端查数用的数据网关
  - `modeling-adapter/`、`consumer-adapter/`：把 knowledge-scaffold 的建模服务（onto-modeling）、agent-solution 的消费端接成上面两份智能体契约
  - `onto-kit/`：这几个服务共用的服务密钥、委托令牌、错误格式和事件流
- `harness/`：openJiuwen harness provider
  - `da-harness/`：把 DeepAnalyze-Java 包成 harness provider（入口点 `deepanalyze`）
  - `lf-harness/`：Loop Forest 的 harness provider（入口点 `loopforest`）
- `swarm-kb-plugin/`：JiuwenSwarm 应用插件（「知识库」管理页、「知识求索」页）
- `deploy/compose/`：Docker Compose 部署清单和构建脚本，说明见其中的 `README.md`；`swarm/patches/` 是开发版 Swarm 的可信层补丁；profile `onto`（`onto/`）部署本体包智能体和它们驱动的建模、消费、评测栈

知识库页左栏是目录树（知识库为根，选中的知识库展开成文件夹树），首页显示文档到分块、生成问题、Wiki 页的数字和各状态的文件数，文件夹页列出这一层的文件，筛选时包括子文件夹。右上角的「上传」把文件、文件夹（保留相对目录）、网页或文本放进当前文件夹，旁边的检索框做检索测试，并在目录树上标出命中所在的文件夹。页面的完整说明见 `swarm-kb-plugin/README.md`。

设计文档见 `docs/`，架构决策见 `docs/decisions/`。第三方代码来源见 `NOTICE`。

## 测试

Python 包要求 3.11 及以上，各包独立安装：

```bash
cd kb-suite/service/kb-service && pip install -e '.[dev]' && python -m pytest -q
cd kb-suite/service/kb-gateway && pip install -e '.[dev]' && python -m pytest -q
cd kb-suite/service/kb-auth && pip install -e '.[dev]' && python -m pytest -q
# 适配服务只用到 kb-service 的 kb_service.text_structure（正文窗口、锚点、逐行查找），装 kb-service 时不装依赖
cd kb-suite/service && pip install --no-deps ./kb-service && pip install -e ./provider-kit -e './weknora-adapter[dev]' -e './da-kb-adapter[dev]' \
  -e './ojw-knora-adapter[dev]' \
  && (cd weknora-adapter && python -m pytest -q) && (cd da-kb-adapter && python -m pytest -q) \
  && (cd ojw-knora-adapter && python -m pytest -q)
cd kb-suite/harness/da-harness && pip install '.[dev]' && python -m pytest -q tests
cd kb-suite/harness/lf-harness && pip install ../da-harness '.[dev]' && python -m pytest -q tests
cd kb-suite/swarm-kb-plugin/frontend && npm ci && npm test && npx tsc --noEmit && KB_APP=kb npx vite build --outDir /tmp/kb-manager
# 本体包智能体：onto-kit 先装，各服务再各自装
cd kb-suite/service/onto-kit && pip install -e '.[dev]' && python -m pytest -q
cd kb-suite/service/onto-hub && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
cd kb-suite/service/onto-data && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
cd kb-suite/service/modeling-adapter && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
cd kb-suite/service/consumer-adapter && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
# 部署脚本里的 seed-onto 和服务账号脚本
cd kb-suite/deploy/compose/onto && pip install pytest httpx && python -m pytest -q tests
```

`service/lf-service` 依赖 openJiuwen 的 Java 构件，要先跑过 `deploy/compose/kbsuite.sh build-da`，再在 `kbs-m2` Maven 卷里执行 `mvn test`。
