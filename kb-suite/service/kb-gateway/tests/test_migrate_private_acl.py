# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""Regression cases for transfer of local private KB ownership."""

import sqlite3
from contextlib import closing

import pytest

from kb_gateway.access import Access, AccessStore, Member
from kb_gateway.migrate_private_acl import migrate
from test_trust import as_user, ids, token, trusted


SOURCE = ("example-source", "example-owner")
TARGET = ("example-destination", "example-user")


@pytest.fixture
def state(tmp_path):
    store = AccessStore(tmp_path / "access.db")
    for kb_id in ("example-first", "example-second"):
        store.put(Access(kb_id, *SOURCE), "setup")
    return store


def test_preview_apply_backup_and_retry(state, tmp_path):
    selected = ["example-first"]
    args = state.path, selected, SOURCE, TARGET
    backup = tmp_path / "original.db"
    assert migrate(*args)["transfer"] == selected
    assert state.get(selected[0]).owner == SOURCE[1]
    assert migrate(*args, apply=True, backup=backup)["backup"] == str(backup)
    assert AccessStore(backup).get(selected[0]) == Access(selected[0], *SOURCE)
    assert state.get(selected[0]) == Access(selected[0], *TARGET)
    assert state.get("example-second") == Access("example-second", *SOURCE)
    retry = migrate(*args, apply=True, backup=backup)
    assert (retry["transfer"], retry["already_at_target"], retry["backup"]) == ([], selected, None)


@pytest.mark.parametrize("conflict", [
    None, Access("excluded", "other-tenant", SOURCE[1]), Access("excluded", SOURCE[0], "other-user"),
    Access("excluded", *SOURCE, tenant_read=True),
    Access("excluded", *SOURCE, members=(Member("user", "example-member", "viewer"),)),
    Access("excluded", *TARGET, tenant_read=True),
])
def test_mixed_plan_fails_without_touching_valid_row(state, tmp_path, conflict):
    if conflict is not None:
        state.put(conflict, "setup")
    backup = tmp_path / "original.db"
    with pytest.raises(ValueError):
        migrate(state.path, ["example-first", "excluded"], SOURCE, TARGET, apply=True, backup=backup)
    assert state.get("example-first") == Access("example-first", *SOURCE)
    assert not backup.exists()


def test_existing_backup_is_preserved(state, tmp_path):
    backup = tmp_path / "existing.db"
    backup.write_bytes(b"example snapshot")
    with pytest.raises(FileExistsError):
        migrate(state.path, ["example-first"], SOURCE, TARGET, apply=True, backup=backup)
    assert backup.read_bytes() == b"example snapshot"
    assert state.get("example-first") == Access("example-first", *SOURCE)


def test_write_failure_rolls_back_batch(state, tmp_path):
    with closing(sqlite3.connect(state.path)) as db:
        db.execute("CREATE TRIGGER simulated_failure BEFORE UPDATE ON kb_access "
                   "WHEN OLD.kb_id='example-second' BEGIN SELECT RAISE(ABORT, 'example error'); END")
    with pytest.raises(sqlite3.IntegrityError):
        migrate(state.path, ["example-first", "example-second"], SOURCE, TARGET,
                apply=True, backup=tmp_path / "original.db")
    assert state.get("example-first") == Access("example-first", *SOURCE)


def test_migration_changes_owner_without_widening_api_access(trusted, tmp_path):
    with trusted("required") as client:
        store = client.app.state.gateway.access
        store.put(Access("kb1", *SOURCE), "synthetic-setup")
        old = as_user(token(SOURCE[1], tenant=SOURCE[0]))
        owner = as_user(token(TARGET[1], tenant=TARGET[0]))
        assert ids(client.get("/v1/kbs", headers=old)) == {"kb1"}
        assert ids(client.get("/v1/kbs", headers=owner)) == set()

        migrate(store.path, ["kb1"], SOURCE, TARGET,
                apply=True, backup=tmp_path / "before-transfer.db")
        listing = client.get("/v1/kbs", headers=owner)
        assert ids(listing) == {"kb1"}
        assert listing.json()["items"][0]["access"]["role"] == "owner"
        assert client.get("/v1/kbs/kb1", headers=owner).status_code == 200
        assert client.post("/v1/kbs/kb1/documents", headers=owner,
                           files={"file": ("synthetic.txt", b"synthetic document")}).status_code == 201

        outsiders = [old, as_user(token("example-outsider", tenant=TARGET[0])),
                     as_user(token(TARGET[1], tenant="example-other-tenant"))]
        for outsider in outsiders:
            assert ids(client.get("/v1/kbs", headers=outsider)) == set()
            assert client.get("/v1/kbs/kb1", headers=outsider).status_code == 403
            assert client.post("/v1/kbs/kb1/documents", headers=outsider,
                               files={"file": ("synthetic.txt", b"synthetic document")}).status_code == 403
