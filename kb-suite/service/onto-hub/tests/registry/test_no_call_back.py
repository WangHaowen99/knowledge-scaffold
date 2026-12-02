"""A request from onto-data never makes onto-hub ask onto-data (the two would wait on each other)."""


def _versions(hub, package_id: str, key: str):
    hub.data.calls.clear()
    response = hub.client.get(f"/v1/packages/{package_id}/versions/1.1.0", headers=hub.headers(key))
    assert response.status_code == 200, response.text
    return response.json(), list(hub.data.calls)


def test_onto_data_reading_a_version_is_not_asked_back(hub, demo_package):
    body, calls = _versions(hub, demo_package, "data")
    assert calls == []
    assert body["version"] == "1.1.0" and body["parent"] == "1.0.0"


def test_other_callers_still_get_the_mapping_health(hub, demo_package):
    hub.registry.data.forget()
    _, calls = _versions(hub, demo_package, "plugin")
    assert any(path.endswith("/mapping/summary") for path in calls)


def test_the_mark_ends_with_the_request(hub, demo_package):
    _, from_data = _versions(hub, demo_package, "data")
    hub.registry.data.forget()
    _, from_plugin = _versions(hub, demo_package, "plugin")
    assert from_data == [] and any(path.endswith("/mapping/summary") for path in from_plugin)
