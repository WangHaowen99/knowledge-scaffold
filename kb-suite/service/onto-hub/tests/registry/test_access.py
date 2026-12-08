"""Roles on packages and the three trust modes."""

import pytest
from onto_kit.caller import Caller

from onto_hub.registry import access as acl


def _caller(user, *, tenant="default", groups=(), roles=(), caps=("read", "write", "manage")):
    return Caller(key="plugin", capabilities=frozenset(caps), user=user, tenant=tenant, groups=tuple(groups),
                  roles=tuple(roles))


PACKAGE = {"tenant": "default", "access": {"owner": "alice", "members": [
    {"type": "user", "id": "bob", "role": "builder"}, {"type": "group", "id": "ops", "role": "asker"},
    {"type": "group", "id": "modelers", "role": "builder"}], "tenant_read": False}}


@pytest.mark.parametrize("caller,role", [
    (_caller("alice"), "owner"),
    (_caller("bob"), "builder"),
    (_caller("carol", groups=["ops"]), "asker"),
    (_caller("carol", groups=["ops", "modelers"]), "builder"),
    (_caller("dave"), None),
    (_caller("erin", roles=["onto-admin"]), "owner"),
    (_caller("erin", roles=["onto-admin"], tenant="other"), None),
    (_caller(None), "owner"),
])
def test_role_of(caller, role):
    assert acl.role_of(caller, PACKAGE) == role


def test_tenant_read_makes_everyone_an_asker():
    package = {**PACKAGE, "access": {**PACKAGE["access"], "tenant_read": True}}
    assert acl.role_of(_caller("dave"), package) == "asker"
    assert acl.role_of(_caller("bob"), package) == "builder"


@pytest.mark.parametrize("role,capability,allowed", [
    ("asker", "read", True), ("asker", "write", False), ("builder", "write", True), ("builder", "manage", False),
    ("owner", "manage", True), (None, "read", False)])
def test_capability_per_role(role, capability, allowed):
    assert acl.allows(role, capability) is allowed


def test_check_hides_and_forbids():
    with pytest.raises(Exception) as hidden:
        acl.check(_caller("dave"), PACKAGE, "read")
    assert hidden.value.status == 404
    with pytest.raises(Exception) as forbidden:
        acl.check(_caller("bob"), PACKAGE, "manage")
    assert forbidden.value.status == 403
    with pytest.raises(Exception) as no_cap:
        acl.check(_caller("alice", caps=("read",)), PACKAGE, "write")
    assert no_cap.value.status == 403


def _shared_package(hub):
    package_id = hub.client.post("/v1/packages", headers=hub.headers(user="alice"), json={"name": "p"}).json()["id"]
    put = hub.client.put(f"/v1/packages/{package_id}/access", headers=hub.headers(user="alice"), json={"members": [
        {"type": "user", "id": "bob", "role": "builder"}, {"type": "user", "id": "carol", "role": "asker"}]})
    assert put.status_code == 200
    return package_id


def test_off_mode_uses_header_users(make_hub):
    hub = make_hub(mode="off")
    package_id = _shared_package(hub)

    def as_user(user):
        return hub.headers(user=user)

    assert hub.client.get(f"/v1/packages/{package_id}", headers=as_user("carol")).json()["access"] == {"role": "asker"}
    assert hub.client.post(f"/v1/packages/{package_id}/requests", headers=as_user("carol"),
                           json={"kind": "add_provenance", "entry_id": "x", "version": "1.0.0"}).status_code == 403
    assert hub.client.patch(f"/v1/packages/{package_id}", headers=as_user("bob"), json={"name": "y"}).status_code == 403
    assert hub.client.get(f"/v1/packages/{package_id}", headers=as_user("dave")).status_code == 404
    assert hub.client.get("/v1/packages", headers=as_user("dave")).json()["total"] == 0
    # the local user (no X-User-Id) is onto-admin
    assert hub.client.patch(f"/v1/packages/{package_id}", headers=hub.headers(), json={"name": "y"}).status_code == 200
    # a key's capabilities limit every user
    assert hub.client.post("/v1/packages", headers=hub.headers("data", user="alice"),
                           json={"name": "q"}).status_code == 403


def test_required_mode(make_hub):
    hub = make_hub(mode="required")
    owner = hub.token("alice")
    created = hub.client.post("/v1/packages", headers=hub.headers(token=owner), json={"name": "p"})
    assert created.status_code == 201 and created.json()["owner"]["id"] == "alice"
    package_id = created.json()["id"]
    # plugin and agent keys must carry a token
    assert hub.client.get("/v1/packages", headers=hub.headers()).status_code == 401
    assert hub.client.get("/v1/packages", headers=hub.headers("agent")).status_code == 401
    # a token with only onto:read narrows the plugin key to read
    reader = hub.token("alice", scope="onto:read")
    assert hub.client.get(f"/v1/packages/{package_id}", headers=hub.headers(token=reader)).status_code == 200
    assert hub.client.patch(f"/v1/packages/{package_id}", headers=hub.headers(token=reader),
                            json={"name": "x"}).status_code == 403
    # X-User-Id is ignored once trust is on
    stranger = hub.token("mallory")
    assert hub.client.get(f"/v1/packages/{package_id}",
                          headers={**hub.headers(token=stranger), "X-User-Id": "alice"}).status_code == 404
    admin = hub.token("root", roles=["onto-admin"])
    as_admin = hub.client.get(f"/v1/packages/{package_id}", headers=hub.headers(token=admin))
    assert as_admin.json()["access"]["role"] == "owner"
    other_tenant = hub.token("root", roles=["onto-admin"], tenant="t2")
    assert hub.client.get(f"/v1/packages/{package_id}", headers=hub.headers(token=other_tenant)).status_code == 404
    # tokens for another audience or expired are refused
    wrong = hub.minter.mint(audience="kb-gateway", user="alice", scope="onto:read")
    assert hub.client.get("/v1/packages", headers=hub.headers(token=wrong)).status_code == 401


def test_optional_mode(make_hub):
    hub = make_hub(mode="optional")
    created = hub.client.post("/v1/packages", headers=hub.headers(token=hub.token("alice")), json={"name": "p"})
    package_id = created.json()["id"]
    # without a token the call acts for the service itself (its key still limits it)
    assert hub.client.get(f"/v1/packages/{package_id}", headers=hub.headers("data")).status_code == 200
    assert hub.client.delete(f"/v1/packages/{package_id}", headers=hub.headers("data")).status_code == 403
    assert hub.client.get(f"/v1/packages/{package_id}",
                          headers=hub.headers(token=hub.token("bob"))).status_code == 404
