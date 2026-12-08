import pytest
from onto_kit.errors import ApiError

from onto_hub.registry.package import parse_package
from onto_hub.registry.views import entry_base, file_tree, graph, search


@pytest.fixture(scope="module")
def package(demo_zip):
    return parse_package(demo_zip("1.3.0"))


def test_two_hop_keeps_center_neighbours_one_second_hop_each_and_referrers(package):
    result = graph(package, center="object:补水泵", mode="two_hop", types=None)
    hops = {n["id"]: n["hop"] for n in result["nodes"]}
    assert hops["object:补水泵"] == 0
    assert {"object:一次网", "object:换热站", "object:补水箱"} <= {k for k, h in hops.items() if h == 1}
    assert hops["rule:补水泵启停"] == 1  # entries referencing the center
    object_neighbours = [k for k, h in hops.items() if h == 1 and k.startswith("object:")]
    second = [e for e in result["edges"] if hops.get(e["source"]) == 2 or hops.get(e["target"]) == 2]
    assert len(second) == len([k for k, h in hops.items() if h == 2])
    parents = [e["source"] if hops[e["source"]] == 1 else e["target"] for e in second]
    assert len(parents) == len(set(parents)) and set(parents) <= set(object_neighbours)
    assert all("object:补水泵" in (e["source"], e["target"]) for e in result["edges"] if e not in second)
    out_edge = next(e for e in result["edges"] if e["target"] == "object:一次网" and e["source"] == "object:补水泵")
    assert out_edge["kind"] == "relation" and out_edge["label"] == "补水" and out_edge["direction"] == "out"
    ref = next(e for e in result["edges"] if e["source"] == "rule:补水泵启停")
    assert ref["kind"] == "reference" and ref["direction"] == "in"


def test_two_hop_type_filter_and_default_center(package):
    result = graph(package, center="object:补水泵", mode="two_hop", types={"object"})
    assert {n["type"] for n in result["nodes"]} == {"object"}
    assert graph(package, center=None, mode="two_hop", types=None)["center"].startswith("object:")
    with pytest.raises(ApiError):
        graph(package, center="object:不存在", mode="two_hop", types=None)


def test_all_mode(package):
    result = graph(package, center=None, mode="all", types=None)
    assert len(result["nodes"]) == 55
    assert sum(1 for e in result["edges"] if e["kind"] == "relation") == 24
    assert result["nodes"][0]["attributes_count"] == 3


def test_entry_base(package):
    entry = entry_base(package, package.by_id["object:补水泵"])
    assert entry["path"] == "objects/补水泵.md"
    supply = {"label": "供水", "target": "object:补水箱", "target_title": "补水箱", "direction": "in"}
    assert supply in entry["relations"]
    assert {"id": "rule:补水泵启停", "type": "rule", "title": "补水泵启停"} in entry["referenced_by"]
    assert entry["sources"][1]["anchor"].endswith("#sheet:Sheet1!A2:F9")


def test_file_tree_counts_entries_per_directory(package):
    tree = {item["path"]: item for item in file_tree(package)}
    assert tree["objects"] == {"path": "objects", "kind": "dir", "count": 18}
    assert tree["scripts"]["count"] == 7
    assert tree["mappings"]["count"] == 1
    assert tree["objects/补水泵.md"]["entry_id"] == "object:补水泵"
    assert tree["scripts/calc_loss_rate.py"]["entry_id"] == "script:calc_loss_rate"
    assert file_tree(package)[0]["path"] == "manifest.yaml"


def test_search_by_title_alias_and_body(package):
    assert search(package, "补水泵")["items"][0]["id"] == "object:补水泵"
    assert search(package, "补水装置")["items"][0]["id"] == "object:补水泵"
    body_hit = search(package, "15 分钟")["items"]
    assert any(i.get("id") == "rule:失水率超限上报" for i in body_hit)
    with pytest.raises(ApiError):
        search(package, "  ")
