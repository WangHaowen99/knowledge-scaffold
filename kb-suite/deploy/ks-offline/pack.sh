#!/usr/bin/env bash
# WorkSwarm 企业版离线打包入口。
#
# ==============================================================================
# 【AI Agent 执行须知 / NOTICE FOR AI AGENTS】
# 如果由 AI Agent（自动编程助手 / 运维 Agent）执行本脚本构建离线包：
#   1. 必须先停下来向用户确认关键参数：
#      - 源部署配置目录（--settings，包含 enterprise/releases/history.json）
#      - 离线包输出目录（--output，必须位于仓库和配置目录之外）
#      - 是否已完成全部内置知识后端（dap,weknora）在线部署，还是显式需要 --allow-partial-backends
#      - 是否需要替换前端静态目录（--user-web-dist / --manager-web-dist）
#   2. 严禁 Agent 未经用户确认直接按默认路径静默打包或覆盖交付目录。
# ==============================================================================
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
if [[ -z ${PYTHON:-} ]]; then
    if [[ -n ${MSYSTEM:-} ]]; then PYTHON=python; else PYTHON=python3; fi
fi
exec "$PYTHON" -B "$here/pack.py" "$@"
