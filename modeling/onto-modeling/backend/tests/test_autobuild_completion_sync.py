"""Synthetic regression coverage for review counts and suggestions after acknowledging an autobuild."""

import pytest

from tests.autobuild_helpers import (COMMANDS, AutoEngine, ab, ask, history, project_events, start, wait_state,  # noqa: F401
                                     wait_until)


@pytest.mark.parametrize("accept_path", ["inbox_item", "inbox_batch", "ledger"])
def test_acknowledged_run_keeps_review_counts_and_next_step_current(ab, accept_path, monkeypatch):
    client, _workspaces, project_id, _root = ab
    AutoEngine.hooks["/ontology-extract-object"] = [ask([
        {"question": "合成编号是否独立", "header": "置信度 0.95",
         "options": [{"label": "独立（推荐）"}, {"label": "合并"}]}])]
    until_node = "core.validate"
    if accept_path == "ledger":
        # 场景模拟命令结束了，但没有写出满足节点完成条件的产物。
        until_node = "trace.trace"
        monkeypatch.delitem(COMMANDS, "/ontology-trace")
    run = start(client, project_id, scope={"until_node": until_node})
    done = wait_state(client, project_id, run["run_id"], "completed")
    assert done["needs_review"] == 1
    assert done["matrix"][-1]["slice_id"] == until_node
    assert done["matrix"][-1]["state"] == "done"
    wait_until(lambda: project_events(project_id, "autobuild.finished"))
    pushed = [event["data"] for event in history(client, project_id, run["conversation_id"])
              if event["type"] == "suggestions.updated"][-1]
    assert pushed["primary"]["label"] == "去复核"
    assert pushed["secondary"][0]["label"] == "场景模拟"
    base = f"/api/v1/projects/{project_id}"
    run_base = f"{base}/autobuild/runs/{run['run_id']}"
    assert client.post(f"{run_base}/acknowledge").status_code == 200
    before = len(project_events(project_id, "autobuild.run.updated"))
    if accept_path == "inbox_item":
        item, = client.get(f"{base}/inbox", params={"filter": "autobuild_review"}).json()["items"]
        response = client.post(f"{base}/inbox/{item['id']}/actions", json={"action": "accept"})
    elif accept_path == "inbox_batch":
        response = client.post(f"{base}/inbox/batch", json={"action": "accept_high_confidence"})
    else:
        response = client.post(f"{run_base}/ledger/accept-high-confidence")
    assert response.status_code == 200
    assert client.get(f"{base}/inbox", params={"filter": "autobuild_review"}).json()["items"] == []
    assert client.get(run_base).json()["needs_review"] == 0
    updates = project_events(project_id, "autobuild.run.updated")[before:]
    assert updates and updates[-1]["data"]["needs_review"] == 0
    assert updates[-1]["data"]["acknowledged"] is True
    suggestions = client.get(f"{base}/flow/suggestions",
                             params={"conversation_id": run["conversation_id"]}).json()
    assert suggestions["primary"]["label"] == "场景模拟"
    assert suggestions["primary"]["action"]["command"] == "/ontology-trace"
