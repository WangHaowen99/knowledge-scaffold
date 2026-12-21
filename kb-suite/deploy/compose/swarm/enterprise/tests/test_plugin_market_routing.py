# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""插件广场走用户级路由：目录读取和安装、卸载免查会话，真实任务目标仍受守卫。"""

import pytest

from agent_gateway.channel_manager.web.outbound import bind_http_session
# 复用目录路由测试的临时生命周期存储与真实分发入口，保证两组例外按同一方式验证。
from test_catalog_routing import dispatch, store, write_record  # noqa: F401  (store 是 fixture)


@pytest.mark.parametrize("method", ["plugin_packages.list", "plugin_packages.show"])
@pytest.mark.parametrize("state", ["new", "delete", "archive"])
def test_plugin_catalog_without_task(store, method, state):
    sid, params = bind_http_session(method, {"user_id": "demo-user", "id": "demo-plugin"}, bind_param=False)
    if state != "new":
        write_record("session", sid, state)
    assert dispatch(method, sid, params) == "admitted"


@pytest.mark.parametrize("method", ["plugin_packages.install", "plugin_packages.uninstall"])
@pytest.mark.parametrize("state", ["delete", "archive"])
def test_plugin_market_writes_use_user_route(store, method, state):
    sid, params = bind_http_session(method, {"user_id": "demo-user", "id": "demo-plugin"}, bind_param=False)
    write_record("session", sid, state)
    assert dispatch(method, sid, params) == "admitted"


@pytest.mark.parametrize("method,sid,params", [
    ("plugin_packages.install", "shared_user_demo-user", {"session_id": "task-a"}),
    ("plugin_packages.install", "shared_user_demo-user", {"project_id": "project-a"}),
    ("plugin_packages.install", "shared_user_other", {}),
    ("plugin_packages.install", "shared_user_demo-user", {"user_id": "other"}),
    ("plugin_packages.install", "task-a", {}),
    ("plugin_packages.uninstall", "task-a", {}),
    ("plugin_packages.uninstall", "shared_user_demo-user", {"project_id": "project-a"}),
    ("plugin_packages.create", "shared_user_demo-user", {}),
])
def test_plugin_market_real_targets_and_writes_still_guarded(store, method, sid, params):
    kind = "project" if "project_id" in params else "session"
    target = params.get(kind + "_id", sid)
    write_record(kind, target, "delete")
    assert dispatch(method, sid, params) == "NOT_FOUND"


@pytest.mark.parametrize("user,channel", [("", "web"), ("demo-user", "cli")])
def test_plugin_market_write_requires_web_identity(store, user, channel):
    sid = "shared_user_demo-user"
    write_record("session", sid, "delete")
    assert dispatch("plugin_packages.install", sid, {}, user=user, channel=channel) == "NOT_FOUND"
