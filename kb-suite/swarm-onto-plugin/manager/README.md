# kb-onto manager：本体包页与连接器页

Swarm 左侧导航「本体包」的 iframe 页面，也是「扩展 › 连接器广场 › 数据源」页签里的 iframe。Vite + React 18 + TypeScript，界面、文案和动画照「统一知识框架演示片 v2」的原型（`css/` 里的设计稿样式原样拷入 `src/styles/`）。

数据全部经插件后端 `kb-onto` 转发，按两份契约取：

- `contracts/ontology-package/v1`（onto-hub）：包、版本、概览、图谱、条目、文件、血缘、差异、设置、评测与优化、事件；
- `contracts/ontology-data/v1`（onto-data）：连接器、AI 填表、测试、读结构、样例、映射、自动映射作业、试查、草稿发布。

## 命令

```bash
npm ci
npx tsc --noEmit
npm test          # node --test，纯逻辑和假数据后端，不需要浏览器
npm run build     # 产物在 dist/（base './'，资源相对路径）
npm run dev       # 开发服务器
```

不连宿主看页面：`http://127.0.0.1:<端口>/?mock=1#/packages/pkg_hs0000000001`。假数据后端（`src/mock/`）按两份契约的路径和形状回数据，内容是演示里合成的「换热站运维」场景；它是单独的分包，只有 `?mock=1` 才加载。`&scene=rev` 预置「AI 配置完、改过、已发布 v1.3.1」，`&scene=bound` 再加上刚保存的图数据库连接器和正在跑的绑定作业（`#/packages/pkg_hs0000000001?ver=1.3.1&tab=ds&sel=con_000000000002&job=job_0001`）。

## 路由（也是别处跳进来的深链接）

| hash | 页面 |
|---|---|
| `#/packages` | 第一个包 |
| `#/packages/<pid>?ver=1.3.0&tab=ov\|g\|f\|l\|ds\|set&sel=…` | 某个包、版本、页签。`sel` 按页签解释：图谱是中心条目（`object:补水泵`，只写 key 当对象），文件是路径，血缘是条目，数据源是对象 key 或连接器 ID |
| `#/packages/<pid>?…&tab=ds&sel=<连接器>&job=<作业>` | 数据源页跟着一个自动映射作业（连接器页保存后「回到 <包名>」用） |
| `#/connectors/new?type=neo4j&package=<pid>&ver=1.3.1&name=管网图谱` | 新建数据源；带 `package` 时保存后自动绑定（`POST …/mapping/auto {connector_id}`）并显示「回到 <包名>」 |
| `#/connectors/<连接器 ID>` | 改已有连接器 |

## 和宿主、插件后端的接口

- **请求**：页面自己连宿主 `/ws`（登录会话取 `localStorage['jiuwenswarm.auth.sessionId']` 放在 `?auth_session=`），调 `plugin.kb_onto.request`，参数 `{service, method, path, query?, body?, if_match?}`，回 `{status, body, headers}`。另用 `plugin.kb_onto.whoami`（设置页认出「我」）和 `plugin.kb_onto.rsi_start`（「用 RSI 优化」第二步，参数是 hub 返回的 `rsi`）。
- **流**：插件 WS `/ws/plugins/kb-onto`，发 `{type:'subscribe', id, service, path, query?, after?}`，收 `event`/`end`/`error`；断线重连后按最后的 `seq` 续订。用到 hub `/v1/events`（`query: {package}`）和 data `/v1/jobs/{id}/events`。
- **跨页跳转**：宿主的导航是 React 状态，iframe 改不了。页面向父窗口（同源）发 `{type: 'kb-onto:navigate', id, target}`，宿主侧切完页回 `{type: 'kb-onto:navigate:ack', id}`；500 ms 没有回音时，包页和连接器页在本 iframe 里打开，其余显示一句提示。`target`：
  - `{kind: 'task', agent: 'kb-modeling'|'kb-consumer', intent: 'new'|'ask'|'build', package?: {id, name, version}, kbs?: [{kb_id, name}], prompt?}`：树上的「+」、头部「提问」「继续构建」；血缘里「请建模补出处」带上 `prompt`（写明条目和文件）和 `kbs`（血缘来源组里带 `kb_id` 的知识库，3 秒内取不到就不带），任务页把包和知识库写进新建模会话的设置、把 `prompt` 填进输入框，由用户发出；
  - `{kind: 'package', hash}`：切到「本体包」导航页并把 iframe 的 hash 设成 `hash`；
  - `{kind: 'connector', hash}`：切到「扩展 › 连接器广场 › 数据源」页签，同上；
  - `{kind: 'kb', kb_id?, doc_id?, kb_name?, title, folder?, page?, quote?}`：出处的「定位」，打开知识库原文（`logic/sources.ts` 的 `sourceTarget`）；出处没有 id 时靠 `kb_name`、`title`、`folder` 由知识库页去查；上传资料和数据表不在知识库里，点了只提示。
- **主题**：只同步宿主 `<html>` 的 `data-theme`、`data-color-mode`；样式用设计稿自己的变量，不拷宿主的 CSS 变量。

## 部署要点

- 构建：`npm ci && npm run build`，把 `dist/` 整个放进插件目录的静态资源（例如 `plugin/kb_onto/frontend/manager/`），插件后端的 `FrontendContribution(nav_key="app:kb-onto", title="本体包", render_mode="iframe", entrypoint=<相对路径>/index.html)` 指向它。资源是相对路径，挂在 `/api/application-plugins/kb-onto/assets/` 下即可。
- 连接器广场的「数据源」页签（F5 出口）渲染同一个 `index.html`，hash 用 `#/connectors/new` 或带上下文的深链接。
- 构建要 Node 18+，跑测试要 Node 22.6+（直接执行 TypeScript）。
- 页面本身不存任何凭据；数据源密码只在连接表单里由用户输入，经插件后端写给 onto-data（`secrets` 只写不读）。
