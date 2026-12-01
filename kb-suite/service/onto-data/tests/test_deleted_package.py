"""A package onto-hub has deleted: ``DELETE /v1/packages/{pid}/mapping`` drops what onto-data kept for it
(contract ontology-data/v1 §4.3), and mappings left over from it no longer keep a connector from being deleted.

Only onto-hub saying the package is gone lets anything go; while it still has the package or cannot say,
everything stays.
"""

from __future__ import annotations

import asyncio

from conftest import PKG, add_connector, job_events, mapping_of
from onto_data.mapping import auto

ORPHAN = "pkg_orphan000001"


def _drop(env, package_id: str = PKG, key: str = "hub", user: str | None = None):
    return env.client.delete(f"/v1/packages/{package_id}/mapping", headers=env.headers(key, user=user))


def _add_version_and_draft(env) -> None:
    current = env.store.get_mapping(PKG, "1.3.0")
    env.store.put_mapping({**current, "version": "1.2.0"})
    env.store.put_draft({"package_id": PKG, "base_version": "1.3.0", "base_rev": current["rev"],
                         "ops": [{"op": "remove", "object": "补水泵"}], "created_by": {"id": "u-owner", "name": "u"}})


def test_drop_removes_every_version_the_draft_and_the_cached_role(mapped):
    _add_version_and_draft(mapped)
    mapping_of(mapped)  # u-owner's role on the package is now cached
    mapped.hub.deleted.add(PKG)
    assert _drop(mapped).status_code == 204
    assert mapped.store.mapping_versions(PKG) == [] and mapped.store.get_draft(PKG) is None
    assert not mapped.store.has_package(PKG)
    # the role is asked again (and onto-hub no longer has the package) instead of read from the cache
    resp = mapped.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=mapped.headers())
    assert resp.status_code == 404
    assert _drop(mapped).status_code == 204


def test_drop_refused_while_onto_hub_has_the_package(mapped):
    resp = _drop(mapped)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "conflict"
    assert mapped.store.mapping_versions(PKG) == ["1.3.0"]


def test_drop_waits_when_onto_hub_cannot_tell(mapped):
    mapped.hub.reachable = False
    assert _drop(mapped).status_code == 503
    mapped.hub.reachable = True
    mapped.hub.deleted.add(PKG)
    mapped.hub.foreign_404 = True  # a 404 page from something that is not onto-hub says nothing
    assert _drop(mapped).status_code == 503
    assert mapped.store.mapping_versions(PKG) == ["1.3.0"]


def test_drop_with_nothing_kept_needs_no_onto_hub(env):
    env.hub.reachable = False
    assert _drop(env, ORPHAN).status_code == 204


def test_drop_needs_manage(mapped):
    mapped.hub.deleted.add(PKG)
    assert _drop(mapped, key="gateway").status_code == 403
    assert mapped.store.has_package(PKG)
    assert _drop(mapped, key="plugin", user="u-asker").status_code == 204


def test_drop_stops_a_running_auto_job(env, monkeypatch):
    async def run_forever(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(auto.AutoRun, "run", run_forever)
    add_connector(env)
    resp = env.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/auto", headers=env.headers(), json={})
    assert resp.status_code == 202, resp.text
    env.hub.deleted.add(PKG)
    assert _drop(env).status_code == 204
    events = job_events(env, resp.json()["job_id"])
    assert events[-1] == ("finished", {"ok": False, "summary": None,
                                       "error": {"code": "cancelled", "message": "本体包已删除"}})
    assert not env.store.has_package(PKG)


# ---------------------------------------------------------------- deleting a connector


def _delete_connector(env):
    return env.client.delete(f"/v1/connectors/{env.connector_id}", headers=env.headers())


def test_mappings_of_deleted_packages_do_not_keep_a_connector(mapped):
    _add_version_and_draft(mapped)
    mapped.hub.deleted.add(PKG)
    assert _delete_connector(mapped).status_code == 204
    assert mapped.store.get_connector(mapped.connector_id) is None
    assert not mapped.store.has_package(PKG)


def test_connector_kept_when_onto_hub_cannot_tell(mapped):
    mapped.hub.reachable = False
    resp = _delete_connector(mapped)
    assert resp.status_code == 409 and resp.json()["error"]["package_id"] == PKG
    mapped.hub.reachable = True
    mapped.hub.deleted.add(PKG)
    mapped.hub.foreign_404 = True
    assert _delete_connector(mapped).status_code == 409
    assert mapped.store.get_connector(mapped.connector_id) is not None
    assert mapped.store.mapping_versions(PKG) == ["1.3.0"]


def test_one_package_still_there_keeps_everything(mapped):
    mapped.store.put_mapping({**mapped.store.get_mapping(PKG, "1.3.0"), "package_id": ORPHAN})
    resp = _delete_connector(mapped)
    assert resp.status_code == 409 and resp.json()["error"]["package_id"] == PKG
    assert mapped.store.mapping_versions(ORPHAN) == ["1.3.0"]
    mapped.hub.deleted.add(PKG)
    assert _delete_connector(mapped).status_code == 204
    assert not mapped.store.has_package(PKG) and not mapped.store.has_package(ORPHAN)
