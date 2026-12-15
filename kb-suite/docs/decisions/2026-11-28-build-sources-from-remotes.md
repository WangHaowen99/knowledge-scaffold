# kb-suite 打包只从远端取源码，只读本仓库和 agent-solution 两个仓

> 历史架构决策。`kb-service` 及专用 DocReader 部署段已失效。当前支持范围见[当前说明](../workswarm-knowledge-retirement.md)。

日期：2026-11-28

## 背景

`deploy/compose/kbsuite.sh` 构建镜像时要求事先克隆多个上游仓库，用 `*_REPO` 变量指向本地克隆：WeKnora（导出配置文件、构建 docreader 覆盖镜像）、DA 原版 TypeScript 源码（DA 原版知识管线，以及给平台知识管线建表）、DeepAnalyze 平台仓（平台知识服务）、jiuwenswarm、agent-core-java、agent-runtime-java、agent-solution。WeKnora 和平台仓取的是本地克隆当前检出的提交，不会自动拉取，打出来的版本取决于这台机器上克隆的状态。另有一套 ARM64 离线打包工具，单独维护一份固定版本，没有合入仓库。

## 决定

- 只保留 `kbsuite.sh` 一套打包方式。
- 不再需要本地克隆：`deploy/compose/sources.sh` 按配置的远端地址和分支取最新提交（可锁定提交号），只下载需要的历史，缓存后复用。地址、分支、锁定提交可以写在环境变量或 `deploy.env` 里。
- 源码只读本仓库和 agent-solution：
  - DA 知识管线只用平台知识服务，平台代码取 agent-solution 里原样同步的副本（`common/agents/deepanalyze-java/DeepAnalyze`）；建表用 agent-solution 的建表包（`common/agents/deepanalyze-java/deploy/postgres`），数据库镜像改为 pgvector 0.8.7 加中文分词。
  - 删除 DA 原版知识管线后端（`da-kb`）。
  - WeKnora 只用发布镜像：去掉配置文件挂载（用镜像自带的配置），kb-service 的 docreader 改用发布镜像（v0.8.3 起带原文定位），不再覆盖 WeKnora 源码。
  - Swarm 默认用 PyPI 发布版；只有 `SWARM_TAG=dev` 时取 jiuwenswarm 源码。
- 例外：DA-java 仍要取 agent-core-java、agent-runtime-java 的源码，因为 agent-solution 依赖的版本（core 0.1.18、runtime 0.1.5）还没有发布到 Maven 仓库。发布后改为直接依赖发布版。
- DA-java 不再打本地补丁：补丁只适用于旧基线，最新的 common 上一个也打不上；问题改在 agent-solution 里修。

## 考虑过的其他做法

- 保留本地克隆，只补一个自动 `git pull`：仍要求打包机准备多个克隆，状态不可控。
- 平台知识管线继续借 DA 原版镜像建表：要多读一个仓的源码，而 agent-solution 已经提供不依赖 DA 后端的建表包。
- 平台知识管线直接用 pgvector 官方镜像：最简单，但没有中文分词，中文关键词检索查不到东西。

## 影响

- 打包机要能访问配置的代码仓库、Docker 镜像源、PyPI、npm 和 Maven 镜像。
- 默认取各分支最新提交，两次打包的结果可能不同；要复现某次打包，用镜像标签里记录的提交号设置 `*_REF`。
- 以前用 paradedb 数据库、经 DA 原版迁移建出来的平台知识管线数据卷，和新的数据库镜像不配套，换镜像前要备份并重建。
- 以前靠本地补丁修的两个 DA-java 问题（团队 MCP 的动态注册复用与回收、会话忙时取消标记被清掉）在最新 common 上没有对应修改，要在新引擎上复测。
