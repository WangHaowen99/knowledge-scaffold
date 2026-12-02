from onto_hub.registry.events import EventHub


def _frames(text):
    return [block for block in text.split("\n\n") if block.startswith("id: ")]


async def test_stream_filters_and_resumes():
    hub = EventHub()
    await hub.publish("package.updated", "pkg_a", {"change": "created"})
    await hub.publish("version.created", "pkg_b", {"version": "1.0.0"})
    await hub.publish("version.created", "pkg_a", {"version": "1.0.0"})
    await hub.log.close()

    async def only_a(event):
        return event.data["package_id"] == "pkg_a"

    frames = _frames("".join([f async for f in hub.stream(0, only_a)]))
    assert [f.split("\n")[0] for f in frames] == ["id: 1", "id: 3"]
    assert "event: version.created" in frames[1] and '"version":"1.0.0"' in frames[1]
    resumed = _frames("".join([f async for f in hub.stream(1, only_a)]))
    assert [f.split("\n")[0] for f in resumed] == ["id: 3"]


async def test_old_events_are_dropped_after_the_buffer():
    clock = [1000.0]
    hub = EventHub(buffer_s=60, clock=lambda: clock[0])
    first = await hub.publish("package.updated", "pkg_a")
    first_time = first.at
    clock[0] = first_time + 120
    await hub.publish("package.updated", "pkg_a")
    assert [e.seq for e in hub.log.events] == [2]


def test_events_endpoint_replays_visible_packages(make_hub):
    hub = make_hub()
    mine = hub.client.post("/v1/packages", headers=hub.headers(user="alice"), json={"name": "a"}).json()["id"]
    hub.client.post("/v1/packages", headers=hub.headers(user="bob"), json={"name": "b"})
    hub.run(hub.registry.events.log.close)
    body = hub.client.get("/v1/events", headers=hub.headers(user="alice")).text
    frames = _frames(body)
    assert len(frames) == 1 and mine in frames[0] and "event: package.updated" in frames[0]
    scoped = hub.client.get("/v1/events", params={"package": mine, "after": 0}, headers=hub.headers(user="alice"))
    assert len(_frames(scoped.text)) == 1
    resumed = hub.client.get("/v1/events", params={"package": mine},
                             headers={**hub.headers(user="alice"), "Last-Event-ID": "1"})
    assert _frames(resumed.text) == []
    assert hub.client.get("/v1/events", params={"package": mine}, headers=hub.headers(user="bob")).status_code == 404


def test_registry_emits_events(hub, demo_package):
    hub.run(hub.registry.set_building, demo_package, run_id="run_1", progress={"step": "objects", "pct": 40})
    hub.run(hub.registry.publish_event, "mapping.updated", demo_package, {"version": "1.1.0", "rev": 8})
    types = [(e.type, e.data.get("package_id")) for e in hub.registry.events.log.events]
    assert ("version.created", demo_package) in types
    assert ("building.progress", demo_package) in types and ("mapping.updated", demo_package) in types
    package = hub.client.get(f"/v1/packages/{demo_package}", headers=hub.headers()).json()
    assert package["status"] == "building" and package["building"]["run_id"] == "run_1"
    hub.run(hub.registry.set_building, demo_package, run_id=None, progress=None)
    assert hub.client.get(f"/v1/packages/{demo_package}", headers=hub.headers()).json()["status"] == "published"
