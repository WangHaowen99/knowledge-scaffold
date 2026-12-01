from onto_hub.registry.provenance import locate, split_anchor

P12 = "file:resource/others/一次网运行调度规程（2025 修订）.pdf#p:12"


def test_anchor_parts():
    assert split_anchor(P12) == ("resource/others/一次网运行调度规程（2025 修订）.pdf", "p:12")
    assert split_anchor("resource/a.pdf") is None
    assert split_anchor("file:../../etc/passwd") is None
    assert locate("p:12") == (12, None)
    assert locate("L18") == (None, "第 18 行")
    assert locate("sheet:Sheet1!A2:F9") == (None, "Sheet1!A2:F9")
    assert locate("") == (None, None)


def test_resolve_anchor_through_materials_and_kb_gateway(hub, demo_package):
    registry = hub.registry
    hub.run(registry.remember_material, demo_package, path="resource/others/一次网运行调度规程（2025 修订）.pdf",
            source={"kind": "kb", "kb_id": "kb-ops", "doc_id": "doc-p12", "title": "旧标题.pdf", "junk": 1})
    doc = hub.run(registry.resolve_anchor, demo_package, P12)
    assert doc == {"kind": "kb", "kb_id": "kb-ops", "doc_id": "doc-p12", "title": "一次网运行调度规程（2025 修订）.pdf",
                   "kb_name": "换热站运维知识库", "folder": "运行规程/一次网", "page": 12, "locator": None}
    # a document deleted from the knowledge base is not resolvable any more
    hub.run(registry.remember_material, demo_package, path="resource/others/失水补水管理规定.docx",
            source={"kind": "kb", "kb_id": "kb-ops", "doc_id": "doc-gone"})
    anchor = "file:resource/others/失水补水管理规定.docx#L18"
    assert hub.run(registry.resolve_anchor, demo_package, anchor) is None
    item = hub.run(registry.source_item, demo_package, anchor, "q")
    assert item["resolvable"] is False and item["doc"]["locator"] == "第 18 行" and item["quote"] == "q"
    # materials without a kb document id are taken as recorded; unknown paths resolve to nothing
    pump = hub.run(registry.resolve_anchor, demo_package, "file:resource/others/补水泵运行维护手册.pdf#p:3")
    assert pump["kb_name"] == "换热站运维知识库" and pump["folder"] == "设备手册" and pump["page"] == 3
    assert hub.run(registry.resolve_anchor, demo_package, "file:resource/others/不存在.pdf#p:1") is None


def test_lineage_view(hub, demo_package):
    url = f"/v1/packages/{demo_package}/versions/1.1.0/lineage"
    body = hub.client.get(url, headers=hub.headers()).json()
    kb, uploads, connector = body["sources"]
    assert (kb["kind"], kb["name"], kb["documents"]) == ("kb", "换热站运维知识库", 18)
    assert (uploads["id"], uploads["documents"]) == ("upload", 2)
    assert connector == {"id": "connector:con_pg", "kind": "connector", "name": "运行数据库", "tables": 5,
                         "items": [{"id": "table:con_pg:pump_spec", "title": "pump_spec", "kind": "table"},
                                   {"id": "table:con_pg:pump_status", "title": "pump_status", "kind": "table"}]}
    assert {i["kind"] for i in kb["items"]} == {"pdf", "doc", "xls"}
    groups = {g["type"]: g for g in body["entries"]}
    assert groups["rule"]["count"] == 13 and len(groups["rule"]["entries"]) == 5
    assert groups["rule"]["entries"][0] == {"id": "rule:定压点低压报警", "title": "定压点低压报警", "sources_count": 1}
    assert body["no_provenance"]["count"] == 5
    assert {e["id"] for e in body["no_provenance"]["entries"]} >= {"object:运行班组", "operation:值班交接"}
    shown = {e["id"] for g in body["entries"] for e in g["entries"]}
    assert body["links"] and all(link["entry_id"] in shown for link in body["links"])
    assert {"source_doc": "doc:resource/others/一次网运行调度规程（2025 修订）.pdf",
            "entry_id": "rule:失水率超限上报"} in body["links"]
    flows = {(f["source"], f["type"]): f["count"] for f in body["flows"]}
    assert flows[(kb["id"], "object")] == 16 and flows[("connector:con_pg", "object")] == 1


def test_lineage_filters(hub, demo_package):
    url = f"/v1/packages/{demo_package}/versions/1.1.0/lineage"
    none = hub.client.get(url, params={"filter": "no_provenance"}, headers=hub.headers()).json()
    assert sum(g["count"] for g in none["entries"]) == 5 and none["links"] == []
    doc = "doc:resource/others/失水补水管理规定.docx"
    by_doc = hub.client.get(url, params={"source": doc}, headers=hub.headers()).json()
    ids = {e["id"] for g in by_doc["entries"] for e in g["entries"]}
    assert ids == {"rule:失水率超限上报", "operation:补水量核算", "metric:补水量", "script:makeup_balance"}
    assert hub.client.get(url, params={"filter": "x"}, headers=hub.headers()).status_code == 400


def test_lineage_entry_with_history(hub, demo_package):
    url = f"/v1/packages/{demo_package}/versions/1.1.0/lineage/entries/rule:失水率超限上报"
    body = hub.client.get(url, headers=hub.headers()).json()
    assert body["entry"]["path"] == "rules/失水率超限上报.md"
    assert body["summary"] == "一次网小时失水率超过 1% 时，值班员 15 分钟内报告调度中心。"
    first = body["sources"][0]
    assert first["anchor"] == P12 and first["resolvable"] is True
    assert first["quote"].startswith("一次网小时失水率超过循环水量的 1% 时")
    assert first["doc"]["page"] == 12 and first["doc"]["folder"] == "运行规程/一次网"
    assert body["history"] == [{"version": "1.0.0", "note": "引入"}, {"version": "1.1.0", "note": "阈值 1.5% → 1%"}]
    missing = hub.client.get(url.replace("rule:失水率超限上报", "rule:无"), headers=hub.headers())
    assert missing.status_code == 404
