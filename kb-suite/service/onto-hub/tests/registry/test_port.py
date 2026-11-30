"""``Registry`` against the ``RegistryPort`` the runs part calls (brief interfaces.md §1.1)."""

import inspect
from typing import Protocol

from onto_kit.caller import Caller

from onto_hub.registry.port import Registry
from onto_hub.registry.seed import seed


class RegistryPort(Protocol):
    async def get_package(self, package_id: str) -> dict | None: ...
    async def get_version(self, package_id: str, version: str) -> dict | None: ...
    async def current_version(self, package_id: str) -> str | None: ...
    async def create_package(self, *, name: str, description: str, owner: str, extends: dict | None = None) -> dict: ...
    async def set_building(self, package_id: str, *, run_id: str | None, progress: dict | None) -> None: ...
    async def register_release(self, package_id: str, *, zip_bytes: bytes, origin: dict, created_by: dict) -> dict: ...
    def zip_path(self, package_id: str, version: str) -> str: ...
    async def entries(self, package_id: str, version: str) -> list[dict]: ...
    async def relations(self, package_id: str, version: str) -> list[dict]: ...
    async def resolve_anchor(self, package_id: str, anchor: str) -> dict | None: ...
    async def remember_material(self, package_id: str, *, path: str, source: dict) -> None: ...
    async def role_of(self, caller, package_id: str) -> str | None: ...
    async def note_session(self, package_id: str, version: str, *, session_id: str, agent: str) -> None: ...
    async def note_question(self, package_id: str, version: str, *, session_id: str) -> None: ...


def test_registry_has_every_port_method_with_compatible_parameters():
    for name, member in inspect.getmembers(RegistryPort, inspect.isfunction):
        if name.startswith("_"):
            continue
        ours = getattr(Registry, name)
        assert inspect.iscoroutinefunction(ours) == inspect.iscoroutinefunction(member), name
        wanted = inspect.signature(member).parameters
        have = inspect.signature(ours).parameters
        for parameter in wanted.values():
            assert parameter.name in have, f"{name}.{parameter.name}"
            assert have[parameter.name].kind == parameter.kind, f"{name}.{parameter.name}"
        extra_required = [p for n, p in have.items() if n not in wanted and p.default is inspect.Parameter.empty]
        assert not extra_required, name


def test_port_flow_as_the_runs_part_uses_it(hub, demo_zip):
    registry = hub.registry
    created = hub.run(registry.create_package, name="换热站运维本体", description="", owner="alice")
    package_id = created["id"]
    assert created["status"] == "building"
    hub.run(registry.set_building, package_id, run_id="run_1", progress={"step": "research"})
    building = hub.run(registry.get_package, package_id)["building"]
    assert building == {"run_id": "run_1", "progress": {"step": "research"}}
    first = hub.run(registry.register_release, package_id, zip_bytes=demo_zip("1.2.0"),
                    origin={"kind": "modeling", "workspace_id": "mw_1", "release_ref": "0.1.3", "run_id": "run_1"},
                    created_by={"id": "alice", "name": "Alice"})
    assert first["version"] == "1.0.0" and first["is_current"] and first["parent"] is None
    assert hub.run(registry.get_package, package_id)["status"] == "published"
    second = hub.run(registry.register_release, package_id, zip_bytes=demo_zip("1.3.0"), origin={}, created_by={})
    assert second["version"] == "1.1.0" and hub.run(registry.current_version, package_id) == "1.1.0"
    assert hub.run(registry.get_version, package_id, "1.0.0")["is_current"] is False
    assert hub.run(registry.get_version, package_id, "9.0.0") is None
    assert hub.run(registry.get_package, "pkg_000000000000") is None
    path = registry.zip_path(package_id, "1.1.0")
    assert path.endswith(f"{package_id}/1.1.0.zip")
    with open(path, "rb") as handle:
        assert handle.read(2) == b"PK"
    entries = hub.run(registry.entries, package_id, "1.1.0")
    assert len(entries) == 55
    rule = next(e for e in entries if e["id"] == "rule:失水率超限上报")
    assert rule["summary"].startswith("一次网小时失水率超过 1%")
    assert rule["sources"][0]["anchor"].endswith("#p:12") and "mapping" not in rule["attributes"]
    relations = hub.run(registry.relations, package_id, "1.1.0")
    assert {"source": "object:补水泵", "label": "补水", "target": "object:一次网"} in relations
    alice = Caller(key="agent", capabilities=frozenset({"read", "write"}), user="alice", tenant="default")
    bob = Caller(key="agent", capabilities=frozenset({"read"}), user="bob", tenant="default")
    assert hub.run(registry.role_of, alice, package_id) == "owner"
    assert hub.run(registry.role_of, bob, package_id) is None
    hub.run(registry.note_session, package_id, "1.1.0", session_id="sw-1", agent="consumer")
    hub.run(registry.note_question, package_id, "1.1.0", session_id="sw-1")
    usage = registry._usage(package_id, "1.1.0")  # pylint: disable=protected-access
    assert usage["locked_sessions"] == 1 and usage["questions_7d_total"] == 1


def test_create_package_with_extends(hub, demo_package):
    extended = hub.client.post("/v1/packages", headers=hub.headers(),
                               json={"name": "派生", "extends": {"package_id": demo_package, "version": "1.1.0"}})
    assert extended.status_code == 201
    assert extended.json()["extends"] == {"package_id": demo_package, "version": "1.1.0"}
    missing = hub.client.post("/v1/packages", headers=hub.headers(),
                              json={"name": "派生", "extends": {"package_id": demo_package, "version": "7.0.0"}})
    assert missing.status_code == 404


def test_seed_registers_demo_versions_with_their_numbers(hub, demo_dir):
    created = hub.run(seed, hub.registry, str(demo_dir))
    assert len(created) == 1
    versions = [v["version"] for v in hub.registry.version_rows(created[0])]
    assert versions == ["1.3.0", "1.2.0"]
    assert hub.run(seed, hub.registry, str(demo_dir)) == []
    access = hub.client.get(f"/v1/packages/{created[0]}/access", headers=hub.headers()).json()
    assert [m["name"] for m in access["members"]] == ["我", "调度中心", "运行班组", "建模组"]
    diff = hub.client.get(f"/v1/packages/{created[0]}/versions/1.3.0/diff", headers=hub.headers()).json()
    assert diff["against"] == "1.2.0" and diff["total"] == 5
