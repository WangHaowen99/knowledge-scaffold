from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from weknora_adapter.authz_sync.mapping import map_snapshot
from weknora_adapter.authz_sync.reader import Agent, Library, Membership, OrgMember, Reader, Share, Snapshot, User
from weknora_adapter.authz_sync.reference import Grade, Reference
from weknora_adapter.authz_sync.runner import Runner


@pytest.fixture
def synthetic():
    at = datetime(2000, 1, 1, tzinfo=timezone.utc)
    return Snapshot(
        at=at,
        tenants=(1, 2, 3),
        organizations=("alpha", "beta"),
        tenant_names={1: "工作空间示例", 2: "  "},
        organization_names={"alpha": "共享空间示例"},
        users=(
            User("viewer", True),
            User("editor", True),
            User("source", True),
            User("creator", True),
            User("inactive", False),
            User("invited", True),
        ),
        memberships=(
            Membership("viewer", 1, "viewer"),
            Membership("editor", 1, "contributor"),
            Membership("editor", 3, "viewer"),
            Membership("source", 2, "contributor"),
            Membership("creator", 2, "contributor"),
            Membership("inactive", 2, "owner"),
        ),
        libraries=(
            Library("own", 1, "viewer"),
            Library("shared", 2, "creator"),
            Library("selected", 2, temporary=True),
            Library("unselected", 2),
            Library("lapsed", 3),
        ),
        org_members=(OrgMember("alpha", 1, "editor"), OrgMember("alpha", 2, "admin"), OrgMember("beta", 2, "admin")),
        shares=(
            Share("main", "shared", "alpha", 2, "admin"),
            Share("left", "lapsed", "beta", 3, "admin"),
            Share("deleted", "missing", "alpha", 2, "editor"),
            Share("org-gone", "selected", "removed", 2, "viewer"),
        ),
        agents=(
            Agent("selected", 2, "selected", ("selected", "own", "missing")),
            Agent("all", 2, "all"),
            Agent("left", 3, "all"),
        ),
        agent_shares=(Share("selected", "selected", "alpha", 2, "viewer"), Share("left", "left", "beta", 3, "viewer")),
    )


def indexed(synthetic):
    desired = map_snapshot(synthetic)
    return (
        {group["id"]: group["members"] for group in desired.identity["groups"]},
        {grant["external_key"]: grant for grant in desired.grants["grants"]},
    )


def test_external_user_identity_includes_only_nonempty_primary_emails(synthetic):
    snapshot = replace(
        synthetic,
        users=(
            User("viewer", True, "viewer@example.com"),
            User("inactive", False, ""),
            User("invited", True),
        ),
    )

    assert map_snapshot(snapshot).identity["users"] == [
        {"id": "ext:wk/inactive", "active": False},
        {"id": "ext:wk/invited", "active": True},
        {"id": "ext:wk/viewer", "active": True, "emails": [{"value": "viewer@example.com", "primary": True}]},
    ]


def test_workspace_groups_have_one_role_per_active_member(synthetic):
    groups, grants = indexed(synthetic)
    assert groups["ext:wk/t1/visitor"] == [{"type": "user", "value": "ext:wk/viewer"}]
    assert groups["ext:wk/t1/editor"] == [{"type": "user", "value": "ext:wk/editor"}]
    assert not groups["ext:wk/t1/owner"] and not groups["ext:wk/t2/owner"]
    assert groups["ext:wk/t1/contrib"] == [
        {"type": "group", "value": f"ext:wk/t1/{tier}"} for tier in ("admin", "editor", "owner")
    ]
    assert groups["ext:wk/t1/all"] == [
        {"type": "group", "value": f"ext:wk/t1/{tier}"} for tier in ("admin", "editor", "owner", "visitor")
    ]
    assert {
        grant["role"]: grant["subject"]["id"]
        for grant in grants.values()
        if grant["resource"] == {"type": "space", "id": "wk_t1"} and grant["subject"]["type"] == "group"
    } == {
        "owner": "ext:wk/t1/owner",
        "wk_admin": "ext:wk/t1/admin",
        "wk_editor": "ext:wk/t1/editor",
        "wk_visitor": "ext:wk/t1/visitor",
    }
    names = {group["id"]: group["displayName"] for group in map_snapshot(synthetic).identity["groups"]}
    assert names["ext:wk/t1/editor"] == "工作空间示例 的编辑组"
    assert names["ext:wk/t1/all"] == "工作空间示例 的全部成员组"
    assert names["ext:wk/t2/contrib"] == "2 的编辑及以上组"
    assert names["ext:wk/oalpha/s1/viewer"] == "共享空间示例 · 只读及以上组（来源 工作空间示例）"
    assert names["ext:wk/oalpha/viewer"] == "共享空间示例 · 全部成员组"
    assert names["ext:wk/obeta/viewer"] == "beta · 全部成员组"


@pytest.mark.parametrize("can_read_name", [True, False])
async def test_reader_selects_only_available_columns(can_read_name):
    connection = SimpleNamespace(
        fetchval=AsyncMock(return_value=can_read_name),
        fetch=AsyncMock(
            return_value=[(1, "工作空间示例" if can_read_name else None)],
        ),
    )
    assert await Reader.named_ids(connection, "public.tenants") == {1: "工作空间示例" if can_read_name else None}
    assert connection.fetch.await_args.args[0].startswith(f"SELECT id, {'name' if can_read_name else 'NULL::text'} ")


def test_shared_library_caps_source_exclusion_and_creator(synthetic):
    groups, grants = indexed(synthetic)
    assert groups["ext:wk/oalpha/s2/viewer"] == [{"type": "group", "value": "ext:wk/t1/all"}]
    assert groups["ext:wk/oalpha/s2/editor"] == [{"type": "group", "value": "ext:wk/t1/contrib"}]
    assert not groups["ext:wk/oalpha/s2/admin"]
    assert [grants[f"share:main:{level}"]["role"] for level in ("viewer", "editor", "admin")] == [
        "wk_share_viewer",
        "wk_share_editor",
        "wk_share_admin",
    ]
    assert grants["creator:shared"]["subject"]["id"] == "ext:wk/creator"
    assert grants["creator:shared"]["role"] == "wk_creator"
    assert "creator:own" not in grants
    assert not any(
        key.startswith(("share:left:", "share:deleted:", "share:org-gone:", "agent-share:left:")) for key in grants
    )
    assert groups["ext:wk/oalpha/viewer"] == [
        {"type": "group", "value": "ext:wk/t1/all"},
        {"type": "group", "value": "ext:wk/t2/all"},
    ]
    assert {key for key in grants if key.startswith("agent-share:selected:")} == {"agent-share:selected:wk_selected"}
    assert grants["agent-share:selected:wk_selected"] == {
        "external_key": "agent-share:selected:wk_selected",
        "subject": {"type": "group", "id": "ext:wk/oalpha/viewer"},
        "role": "wk_share_viewer",
        "resource": {"type": "kb", "id": "wk_selected"},
    }
    assert map_snapshot(synthetic).identity["agents"] == []


def test_reference_reads_and_all_agent_expansion(synthetic):
    ref = Reference(synthetic)
    assert ref.user("viewer", "shared") == Grade.READ
    assert ref.user("viewer", "selected") == Grade.READ
    assert ref.user("viewer", "unselected") == Grade.NONE
    assert ref.user("source", "shared") == Grade.READ
    assert ref.user("source", "lapsed") == Grade.NONE
    assert ref.user("editor", "lapsed") == Grade.READ
    assert ref.user("inactive", "shared") == ref.user("invited", "shared") == Grade.NONE
    assert {kind for kind, *_ in ref.pairs()} == {"user"}

    all_state = replace(synthetic, agent_shares=synthetic.agent_shares + (Share("all", "all", "alpha", 2, "admin"),))
    _, grants = indexed(all_state)
    assert grants["agent-share:all:wk_t2"]["role"] == "wk_share_viewer"
    assert grants["agent-share:all:wk_t2"]["resource"] == {"type": "space", "id": "wk_t2"}
    assert Reference(all_state).user("viewer", "unselected") == Grade.READ


async def test_runner_deduplicates_and_retries_whole_snapshot(synthetic):
    reader = SimpleNamespace(read=AsyncMock(return_value=synthetic))
    client = SimpleNamespace(replace=AsyncMock(return_value={"added": 0, "updated": 0, "deleted": 0}))
    evaluator = SimpleNamespace(evaluate=AsyncMock(side_effect=lambda rows, *, context: [False] * len(rows)))
    runner = Runner(reader, client, evaluator)
    assert await runner.once()
    assert [item.args[0] for item in client.replace.await_args_list] == ["resources", "identity", "grants"]
    assert runner.latest["comparison"]["differences"] > 0
    client.replace.reset_mock()
    evaluator.evaluate.reset_mock()
    reader.read.return_value = replace(synthetic, at=synthetic.at + timedelta(seconds=1))
    assert await runner.once()
    client.replace.assert_not_awaited()
    evaluator.evaluate.assert_not_awaited()
    assert runner.latest["deltas"]["identity"] == {"added": 0, "updated": 0, "deleted": 0}

    reader.read.side_effect = RuntimeError("read failure")
    assert not await runner.once()
    client.replace.assert_not_awaited()
    assert runner.latest["comparison"] is None
    assert runner.latest["error"] == {"stage": "read", "reason": "RuntimeError"}
    reader.read.side_effect = None
    reader.read.return_value = replace(synthetic, shares=synthetic.shares * 2)
    assert not await runner.once()
    client.replace.assert_not_awaited()

    reader.read.return_value = replace(synthetic, shares=())
    client.replace.side_effect = [{"added": 1, "updated": 0, "deleted": 0}, RuntimeError("write failure")]
    assert not await runner.once()
    assert [item.args[0] for item in client.replace.await_args_list] == ["resources", "identity"]
    assert runner.latest["deltas"] == {"resources": {"added": 1, "updated": 0, "deleted": 0}}
    client.replace.reset_mock(side_effect=True)
    assert await runner.once()
    assert [item.args[0] for item in client.replace.await_args_list] == ["resources", "identity", "grants"]


async def test_runner_reports_compare_failure_and_recovers_without_rewriting(synthetic):
    reader = SimpleNamespace(read=AsyncMock(return_value=synthetic))
    client = SimpleNamespace(replace=AsyncMock(return_value={"added": 1, "updated": 0, "deleted": 0}))
    evaluator = SimpleNamespace(evaluate=AsyncMock(side_effect=RuntimeError("private details")))
    runner = Runner(reader, client, evaluator)
    assert not await runner.once()
    assert runner.latest["error"] == {"stage": "compare", "reason": "RuntimeError"}
    assert runner.latest["comparison"] is None
    assert runner.latest["finished_at"] >= runner.latest["started_at"]

    def alternating(rows, *, context):
        return [True, False] * (len(rows) // 2)

    client.replace.reset_mock()
    evaluator.evaluate.side_effect = alternating
    assert await runner.once()
    client.replace.assert_not_awaited()
    result = runner.latest["comparison"]
    assert result["total"] == result["matched"] + result["differences"]
    assert result["differences"] > 20
    assert len(result["examples"]) == 20
    assert set(result["examples"][0]) == {"pair", "subject_type", "expected", "actual"}


async def test_runner_compares_on_start_elapsed_interval_and_actual_writes(synthetic, monkeypatch):
    from weknora_adapter.authz_sync import runner as runner_module

    now = 1000
    monkeypatch.setattr(runner_module, "monotonic", lambda: now)
    reader = SimpleNamespace(read=AsyncMock(return_value=synthetic))
    client = SimpleNamespace(replace=AsyncMock(return_value={"added": 0, "updated": 0, "deleted": 0}))
    evaluator = SimpleNamespace(evaluate=AsyncMock(side_effect=lambda rows, *, context: [False] * len(rows)))
    runner = Runner(reader, client, evaluator, compare_seconds=600)
    assert await runner.once()
    first_comparison_at = runner.latest["last_comparison_at"]
    assert first_comparison_at
    expected = {"context": {"operation": "sync:compare", "client": "weknora-authz-sync"}}
    assert all(call.kwargs == expected for call in evaluator.evaluate.await_args_list)
    evaluator.evaluate.reset_mock()
    now += 599
    reader.read.return_value = replace(synthetic, shares=())
    assert await runner.once()
    evaluator.evaluate.assert_not_awaited()
    assert runner.latest["last_comparison_at"] == first_comparison_at
    now += 1
    assert await runner.once()
    evaluator.evaluate.assert_awaited()
    evaluator.evaluate.reset_mock()
    now += 1
    reader.read.return_value = synthetic
    client.replace.return_value = {"added": 0, "updated": 1, "deleted": 0}
    assert await runner.once()
    assert all(call.kwargs == expected for call in evaluator.evaluate.await_args_list)
    evaluator.evaluate.assert_awaited()
