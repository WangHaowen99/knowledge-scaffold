"""Deleting a package has onto-data drop its mappings (ontology-data/v1 §4.3).

onto-data failing or missing does not stop the deletion.
"""

from __future__ import annotations

import logging

import httpx

from onto_hub.clients.data import answering_onto_data


def _delete(hub, package_id: str) -> httpx.Response:
    return hub.client.delete(f"/v1/packages/{package_id}", headers=hub.headers())


def _gone(hub, package_id: str) -> bool:
    return hub.client.get(f"/v1/packages/{package_id}", headers=hub.headers()).status_code == 404


def test_deleting_a_package_drops_its_mappings(hub, demo_package):
    assert _delete(hub, demo_package).status_code == 204
    assert _gone(hub, demo_package)
    [drop] = hub.data.drops
    assert drop.url.path == f"/v1/packages/{demo_package}/mapping"
    # onto-hub's own key at onto-data, for no user: onto-data asks onto-hub whether the package is gone
    assert drop.headers["authorization"].startswith("Bearer ")
    assert "x-user-id" not in drop.headers and "x-delegation-token" not in drop.headers


def test_onto_data_answering_an_error_does_not_stop_the_deletion(hub, demo_package, caplog):
    hub.data.up = False
    with caplog.at_level(logging.WARNING, logger="onto_hub.clients.data"):
        assert _delete(hub, demo_package).status_code == 204
    assert _gone(hub, demo_package)
    assert any(demo_package in r.getMessage() and "HTTP 503" in r.getMessage() for r in caplog.records)


def test_onto_data_unreachable_does_not_stop_the_deletion(hub, demo_package, caplog):
    hub.data.reachable = False
    with caplog.at_level(logging.WARNING, logger="onto_hub.clients.data"):
        assert _delete(hub, demo_package).status_code == 204
    assert _gone(hub, demo_package)
    assert any(demo_package in r.getMessage() and "unavailable" in r.getMessage() for r in caplog.records)


def test_without_onto_data_the_package_is_deleted(make_hub, upload, demo_zip):
    hub = make_hub(with_data=False)
    package_id = hub.client.post("/v1/packages", headers=hub.headers(), json={"name": "示例本体"}).json()["id"]
    assert upload(hub, package_id, demo_zip("1.2.0")).status_code == 201
    assert _delete(hub, package_id).status_code == 204
    assert _gone(hub, package_id)


def test_not_asked_while_answering_onto_data(hub):
    client = hub.registry.data

    async def from_onto_data() -> bool:
        answering_onto_data()
        return await client.drop_package("pkg_example0001")

    assert hub.run(from_onto_data) is False
    assert hub.data.drops == []
    # the mark belongs to that request only
    assert hub.run(client.drop_package, "pkg_example0001") is True
    assert len(hub.data.drops) == 1


def test_onto_data_learns_the_package_is_gone(hub, demo_package):
    """What onto-data asks before it drops anything: the package with its key and no user, not asked back."""
    path = f"/v1/packages/{demo_package}"
    hub.data.calls.clear()
    assert hub.client.get(path, headers=hub.headers("data")).status_code == 200
    assert hub.data.calls == []
    assert _delete(hub, demo_package).status_code == 204
    resp = hub.client.get(path, headers=hub.headers("data"))
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"


def test_onto_data_sees_every_tenant_package_without_a_token(make_hub):
    hub = make_hub(mode="required")
    created = hub.client.post("/v1/packages", json={"name": "示例本体"},
                              headers=hub.headers(token=hub.token(tenant="tenant-b")))
    assert created.status_code == 201, created.text
    assert hub.client.get(f"/v1/packages/{created.json()['id']}", headers=hub.headers("data")).status_code == 200
