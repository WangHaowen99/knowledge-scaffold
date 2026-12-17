#!/usr/bin/env bash
# Upgrade a legacy directory and migrate merged Auth ownership when needed.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ask() {
    local prompt="$1" answer
    printf '%s' "${prompt}" >/dev/tty
    IFS= read -r answer </dev/tty || exit 1
    [ -n "${answer}" ] || { printf '输入不能为空\n' >&2; exit 1; }
    printf '%s' "${answer}"
}

configured_port() {
    local value
    value=''
    if [ -f "$1" ]; then
        value="$(sed -n "s/^[[:space:]]*\(export[[:space:]][[:space:]]*\)\{0,1\}$2[[:space:]]*=[[:space:]]*//p" "$1" | tail -n 1)"
    fi
    value="${value%$'\r'}"
    value="$(printf '%s' "${value}" | sed -E "s/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//")"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
    printf '%s' "${value:-$3}"
}

legacy_dir="$(ask '请输入旧合并部署根目录（将自动迁移 Auth 所有权）：')"
if [ -n "${INSTALL_ROOT+x}" ]; then
    install_root="${INSTALL_ROOT:-/opt/onto-agent-stack}"
else
    if [ "$(basename "${legacy_dir}")" = onto-agent ]; then
        install_root="$(dirname "${legacy_dir}")"
    else
        install_root="${legacy_dir}"
    fi
fi
consumer_package="$(ask '请输入新版 Consumer 发布包路径：')"
auth_package="$(ask '请输入独立 Auth 发布包路径：')"
onto_package="$(ask '请输入 Onto Modeling 发布包路径：')"
hub_package="$(ask '请输入 Knowledge Hub 发布包路径：')"
evaluation_package="$(ask '请输入评测发布包路径：')"
existing_onto_env="${install_root}/onto-modeling/.env"
existing_port=""
if [ -f "${existing_onto_env}" ]; then
    existing_port="$(sed -n 's/^ONTO_WEB_PORT=//p' "${existing_onto_env}" | tail -n 1)"
fi

if [ -n "${existing_port}" ]; then
    onto_port="${existing_port}"
    printf '沿用现有 Onto Modeling 宿主端口：%s\n' "${onto_port}" >/dev/tty
else
    onto_port="$(ask '请输入 Onto Modeling 宿主端口：')"
fi
case "${onto_port}" in
    ''|*[!0-9]*) printf 'Onto Modeling 宿主端口必须为 1 到 65535 的整数\n' >&2; exit 1 ;;
esac
[ "${onto_port}" -ge 1 ] && [ "${onto_port}" -le 65535 ] \
    || { printf 'Onto Modeling 宿主端口必须为 1 到 65535 的整数\n' >&2; exit 1; }

consumer_env="${legacy_dir}/backend/.env"
backend_port="$(configured_port "${consumer_env}" BACKEND_PORT 5055)"
mcp_port="$(configured_port "${consumer_env}" MCP_SERVER_PORT 7488)"
frontend_port="$(configured_port "${consumer_env}" FRONTEND_PORT 8888)"
legacy_port_env="${legacy_dir}/.env"
backend_port="$(configured_port "${legacy_port_env}" BACKEND_PORT "${backend_port}")"
mcp_port="$(configured_port "${legacy_port_env}" MCP_SERVER_PORT "${mcp_port}")"
frontend_port="$(configured_port "${legacy_port_env}" FRONTEND_PORT "${frontend_port}")"
printf '\n即将执行的升级配置：\n  模式：旧部署升级（必要时迁移 Auth 所有权）\n  原 Consumer 安装目录：%s\n  其他组件目标目录：%s\n  本次使用的 Consumer 端口：Backend=%s，MCP=%s，Frontend=%s\n  Onto Modeling 宿主端口：%s\n  Consumer 发布包：%s\n  独立 Auth 发布包：%s\n  Onto Modeling 发布包：%s\n  Knowledge Hub 发布包：%s\n  评测发布包：%s\n' \
    "${legacy_dir}" "${install_root}" "${backend_port}" "${mcp_port}" "${frontend_port}" \
    "${onto_port}" "${consumer_package}" \
    "${auth_package}" "${onto_package}" "${hub_package}" "${evaluation_package}" >/dev/tty
printf '确认开始执行？[y/N]：' >/dev/tty
confirmation=''
IFS= read -r confirmation </dev/tty || true
case "${confirmation}" in
    y|Y) ;;
    *) printf '已取消，未执行部署或升级\n' >/dev/tty; exit 0 ;;
esac

BACKEND_PORT="${backend_port}" MCP_SERVER_PORT="${mcp_port}" FRONTEND_PORT="${frontend_port}" \
ONTO_WEB_PORT="${onto_port}" bash "${script_dir}/install-consumer-modeling.sh" \
    --upgrade-from "${legacy_dir}" \
    --consumer-package "${consumer_package}" \
    --auth-package "${auth_package}" \
    --onto-modeling-package "${onto_package}" \
    --knowledge-hub-package "${hub_package}" \
    --evaluation-package "${evaluation_package}"
