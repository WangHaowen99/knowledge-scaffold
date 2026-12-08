import io
import json
import zipfile

from onto_hub.registry.mappings import digest, field_type, object_data_mappings, render_zip
from onto_hub.registry.package import parse_package


def test_generated_mapping_names_objects_not_tables(demo_zip):
    package = parse_package(demo_zip("1.3.0"))
    mapping = object_data_mappings(package)
    assert mapping["schema_version"] == "0.1" and mapping["default_provider_alias"] == "data"
    assert len(mapping["objects"]) == 18
    pump = mapping["objects"]["补水泵"]
    assert pump["resource"] == "补水泵"
    assert pump["primary_key"] == ["泵编号"]
    assert pump["fields"]["额定流量"] == {"source": "额定流量", "type": "number", "required": False}
    assert all("source_column" not in f for f in pump["fields"].values())
    # no primary or required attribute: the first attribute
    assert mapping["objects"]["一次网"]["primary_key"] == ["循环水量"]


def test_original_primary_key_and_types_are_kept(sample_zip):
    mapping = object_data_mappings(parse_package(sample_zip))
    change = mapping["objects"]["工程变更"]
    assert change["resource"] == "工程变更"
    assert change["primary_key"] == ["change_id"]
    assert change["fields"]["approved_at"]["type"] == "datetime"


def test_field_types():
    assert field_type("文本") == "string"
    assert field_type("数值") == "number"
    assert field_type("枚举") == "string"
    assert field_type("整数") == "integer"
    assert field_type("", "m³/h") == "number"
    assert field_type("whatever") == "string"


def test_render_replaces_mapping_and_version_and_keeps_entries(demo_zip):
    package = parse_package(demo_zip("1.3.0"))
    data = render_zip(package, "1.1.0")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        assert names == sorted(names)
        assert all(n.startswith("heat-station-ops/") for n in names)
        manifest = archive.read("heat-station-ops/manifest.yaml").decode()
        mapping = json.loads(archive.read("heat-station-ops/mappings/object-data-mappings.json"))
        pump = archive.read("heat-station-ops/objects/补水泵.md")
    assert "version: 1.1.0" in manifest and "version: 1.3.0" not in manifest
    assert mapping["objects"]["补水泵"]["resource"] == "补水泵"
    assert pump == package.files["objects/补水泵.md"]
    assert render_zip(package, "1.1.0") == data
    assert digest(data).startswith("sha256:") and len(digest(data)) == 71


def test_revision_mapping_file_leaves_out_attributes_onto_data_no_longer_serves(hub, demo_zip):
    import json
    import zipfile
    from io import BytesIO

    registry = hub.registry
    package_id = hub.run(registry.create_package, name="p", description="", owner="alice")["id"]
    hub.run(registry.register_release, package_id, zip_bytes=demo_zip("1.3.0"), origin={}, created_by={})
    served = {"objects": {"补水泵": {"fields": {"泵编号": {}, "型号": {}}}}}
    revision = hub.run(registry.register_revision, package_id, parent="1.0.0", origin={"kind": "mapping"},
                       created_by={}, data_mappings=served)
    assert revision["version"] == "1.0.1"
    with zipfile.ZipFile(registry.zip_path(package_id, "1.0.1")) as archive:
        name = next(n for n in archive.namelist() if n.endswith("mappings/object-data-mappings.json"))
        mapping = json.loads(archive.read(name))
    assert set(mapping["objects"]["补水泵"]["fields"]) == {"泵编号", "型号"}
    assert "一次网" in mapping["objects"], "objects onto-data does not list keep every attribute"
