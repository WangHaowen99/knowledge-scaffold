"""插件开发开放开关：仅使用合成项目、草稿和请求，不启动真实模型。"""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.api.errors import ApiError
from app.governance import config_registry
from app.main import app
from app.services import auth, conversation_store, streams
from app.services.agent_sessions import SessionManager
from app.services.packs import builtin
from app.services.plugin_mode import assembly, drafts
from app.services.workspace import WorkspaceManager
from tests.test_private_packs import AS_OWNER, project


@pytest.fixture()
def env(tmp_path, monkeypatch):
    builtin.clear_cache()
    assembly.clear_cache()
    drafts.clear_cache()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "BACKUP_INTERVAL_HOURS", 0)
    manager = WorkspaceManager(tmp_path / "data", Path(config.ASSETS_DIR))
    monkeypatch.setattr(deps, "workspaces", manager)
    monkeypatch.setattr(auth, "ENABLED", True)
    monkeypatch.setattr(auth, "verify_access_token", lambda token: {"sub": "operator_a", "role": "user"}
                        if token == "owner-token" else None)
    streams.reset_all()
    yield TestClient(app), manager, tmp_path
    streams.reset_all()
    builtin.clear_cache()
    assembly.clear_cache()
    drafts.clear_cache()


def assert_closed(response):
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "feature_disabled"
    assert response.json()["message"] == "插件开发暂未开放"


def test_default_closed_and_explicit_reopen(monkeypatch):
    key = "ONTO_WEB_PLUGIN_DEV_ENABLED"
    monkeypatch.delenv(key, raising=False)
    assert config_registry.env_value(key) is False
    monkeypatch.setenv(key, "true")
    assert config_registry.env_value(key) is True
    monkeypatch.setenv(key, "invalid")
    assert config_registry.env_value(key) is False


def test_client_config_and_create_preserve_history(env, monkeypatch):
    client, _manager, _tmp = env
    pid = project(client)
    url = f"/api/v1/projects/{pid}/conversations"
    monkeypatch.setattr(config, "PLUGIN_DEV_ENABLED", True)
    old = client.post(url, json={"kind": "plugin"}, headers=AS_OWNER).json()["id"]
    monkeypatch.setattr(config, "PLUGIN_DEV_ENABLED", False)
    assert client.get("/api/v1/client-config").json()["features"]["plugin_dev"] is False
    before = conversation_store.list_conversations(pid)
    assert_closed(client.post(url, json={"kind": "plugin"}, headers=AS_OWNER))
    assert conversation_store.list_conversations(pid) == before
    assert client.get(f"{url}/{old}", headers=AS_OWNER).status_code == 200
    assert client.get(f"{url}/{old}/messages", headers=AS_OWNER).status_code == 200
    assert client.post(url, json={}, headers=AS_OWNER).status_code == 201
    assert client.get("/api/v1/packs", headers=AS_OWNER).status_code == 200
    monkeypatch.setattr(config, "PLUGIN_DEV_ENABLED", True)
    assert client.get("/api/v1/client-config").json()["features"]["plugin_dev"] is True
    assert client.post(url, json={"kind": "plugin"}, headers=AS_OWNER).status_code == 201


@pytest.mark.parametrize("suffix,body", [
    ("messages", {"text": "合成插件需求"}),
    ("retry", {}),
    ("next/start", {}),
    ("questions/question_demo/answer", {"option_id": "0.0"}),
    ("permissions/permission_demo", {"behavior": "allow"}),
])
def test_existing_plugin_conversation_cannot_execute(env, monkeypatch, suffix, body):
    client, _manager, _tmp = env
    pid = project(client)
    cid = conversation_store.create(pid, kind="plugin")["id"]
    monkeypatch.setattr(config, "PLUGIN_DEV_ENABLED", False)
    assert_closed(client.post(f"/api/v1/projects/{pid}/conversations/{cid}/{suffix}",
                              json=body, headers=AS_OWNER))


def test_closed_mode_blocks_draft_changes_but_allows_skill_download(env, monkeypatch):
    client, _manager, _tmp = env
    pid = project(client)
    monkeypatch.setattr(config, "PLUGIN_DEV_ENABLED", False)
    base = f"/api/v1/projects/{pid}/plugin-drafts/draft-demo"
    assert_closed(client.put(f"{base}/files", json={"path": "manifest.yaml", "content": "synthetic"}, headers=AS_OWNER))
    assert_closed(client.post(f"{base}/install", json={}, headers=AS_OWNER))
    assert client.get("/api/v1/packs/dev-skills/download", headers=AS_OWNER).status_code == 200
    assert client.get(f"/api/v1/projects/{pid}/plugin-drafts", headers=AS_OWNER).status_code == 200


def test_internal_submit_and_next_reject_before_engine_or_queue_mutation(env, monkeypatch):
    client, manager, _tmp = env
    pid = project(client)
    cid = conversation_store.create(pid, kind="plugin")["id"]
    monkeypatch.setattr(config, "PLUGIN_DEV_ENABLED", False)
    sessions = SessionManager()
    for operation in [
        lambda: sessions.submit(pid, manager.project_root(pid), "合成需求", cid),
        lambda: sessions.start_next(pid, cid),
    ]:
        with pytest.raises(ApiError) as caught:
            asyncio.run(operation())
        assert caught.value.code == "feature_disabled"
    assert not sessions._sessions
    assert not sessions._next
