"""Synthetic enterprise WeKnora responses, using the same delegated users and policy as DA."""

import json
import secrets
from ipaddress import IPv4Address, IPv6Address

import httpx
import pytest

from kb_gateway.config import ConfigError, parse_backends
from kb_gateway.registry import Registry

from conftest import KEY_ENV, FakeProvider, auth
from test_end_user_authz import _mcp
from test_enterprise import create, delegated, enterprise as enterprise
from test_trust import as_user, token

KB = "wk_kb1"
LIBRARY = f"/v1/kbs/{KB}"
DOC = "wk_00000000-0000-4000-8000-000000000001"
HIDDEN = "wk_00000000-0000-4000-8000-000000000002"
DOCUMENT = f"/v1/documents/{DOC}"
CONTEXT = "/v1/sessions/sess-1/knowledge-context"
MEMBER = ("org_a", "operator_b")
READ = {"kb.view", "kb.retrieve"}
CONFIG = {"chunk_size": 800, "chunk_overlap": 80, "wiki_enabled": True}
SCHEMA = {
    "type": "object",
    "properties": {
        "chunk_size": {"type": "integer"},
        "chunk_overlap": {"type": "integer"},
        "wiki_enabled": {"type": "boolean"},
    },
}


def calls(policy, endpoint):
    return [body for path, body in policy.calls if path == f"/enterprise/v1/{endpoint}"]


class WeKnora(FakeProvider):
    def __init__(self):
        super().__init__("weknora", "wk_", [
            "kbs.write", "ingest.file", "ingest.text", "ingest.url", "documents.delete", "documents.reprocess",
            "documents.cancel", "documents.file", "wiki.read", "content.structure", "grep", "uploads",
            "mineru.settings", "folders", "folders.delete", "search.options", "media.settings", "settings",
        ])
        self.kbs[KB].update(config=CONFIG, description="synthetic description", stats={"documents": 2})
        self.docs.clear()
        for doc_id, label in ((DOC, "visible"), (HIDDEN, "excluded")):
            self.docs[doc_id] = dict(id=doc_id, kb_id=KB, title=label, file_name=f"{label}.md", folder_path=label,
                                     parse_status="completed", summary=label, _l1=f"# {label}\n\nsample {label}")
        self.created = []
        self.ingested = []
        self.top_k = []
        self.pages = {}
        for slug, sources in (("entity/demo", [DOC]), ("mixed", [DOC, HIDDEN]), ("linked", [DOC]), ("empty", [])):
            links = [{"slug": "mixed", "title": "excluded"}] if slug == "linked" else []
            self.pages[slug] = dict(slug=slug, title=slug, content="visible" if slug == "entity/demo" else "excluded",
                                    source_doc_ids=sources, sources=[{"id": d} for d in sources],
                                    links_to=links, linked_from=[], out_links=[x["slug"] for x in links], in_links=[])

    def handle(self, request):
        path, method = request.url.path, request.method
        if path == "/v1/capabilities":
            return self._json({**super().handle(request).json(), "config_schema": SCHEMA, "settings_schema": SCHEMA})
        assert request.headers["x-tenant-id"] == request.headers["x-group-id"]
        assert "x-end-user-token" not in request.headers
        if path == "/v1/kbs" and method == "POST":
            body = json.loads(request.content)
            self.created.append(body)
            return self._json(dict(body, id="wk_new", stats={}), 201)
        if path == LIBRARY and method == "PATCH":
            self.kbs[KB].update(json.loads(request.content))
        if method == "DELETE" and path in (LIBRARY, DOCUMENT, f"{LIBRARY}/folders"):
            return httpx.Response(204)
        if path == f"{DOCUMENT}/cancel":
            return self._json(dict(self._doc(self.docs[DOC]), parse_status="cancelled"))
        if method == "POST" and path.startswith(f"{LIBRARY}/documents"):
            kind = path.split("/")[-1]
            if kind == "documents":
                if self.ingested:
                    return self._json({"error": {"existingDocId": HIDDEN}}, 409)
                self.ingested.append(request.content)
            else:
                self.ingested.append(json.loads(request.content))
            return self._json({"id": f"wk_{kind}", "kb_id": KB, "title": kind}, 201)
        if path == "/v1/search":
            body = json.loads(request.content)
            assert body["kb_ids"] == [KB]
            self.top_k.append(body["top_k"])
            hits = []
            for doc, row in self.docs.items():
                hits.append(dict(doc_id=doc, kb_id=KB, chunk_id=f"{doc}-c1", seq=1, anchor_id=None, chunk_type="text",
                                 title=row["title"], content=row["_l1"], score=0.8))
            if body.get("include_wiki", True):
                for slug, page in self.pages.items():
                    hits.append(dict(doc_id="", kb_id=KB, chunk_id="wk_page", chunk_type="wiki_page",
                                     wiki_type="entity", wiki_slug=slug, wiki_sources=[], title=slug,
                                     content=page["content"], score=0.5))
            return self._json({"items": hits})
        if path == f"{LIBRARY}/wiki/page" and method == "GET":
            return self._json(self.pages[request.url.params["slug"]])
        return super().handle(request)


@pytest.fixture
def mixed(enterprise):
    build, policy, providers = enterprise
    wk = providers["weknora"] = WeKnora()
    policy.owners[KB] = ("org_a", "operator_a")
    for doc in wk.docs.values():
        policy.documents[KB, doc["id"]] = doc["file_name"]
    return build, policy, wk


@pytest.mark.parametrize(("names", "default"), [
    (["ojw", "weknora", "dap"], "dap"), (["ojw", "weknora"], "weknora"), (["weknora"], "weknora"),
    (["ojw"], "ojw"),
])
async def test_registry_prioritizes_managed_providers(names, default):
    prefixes = {"dap": "dap_", "weknora": "wk_", "ojw": "ojw_"}
    rows = []
    expected = {}
    for index, name in enumerate(names):
        prefix = prefixes.get(name, "")
        rows.append(dict(id=name, id_prefix=prefix, default=index == 0, base_url="https://example.org"))
        expected[name] = prefix
    registry = Registry.from_configs(parse_backends({"backends": rows}))
    try:
        assert registry.enterprise_only() == expected
        assert registry.default.id == default
        for name in names:
            prefix = prefixes.get(name, "")
            backend = registry.route(prefix + "demo")
            assert backend.id == name and backend.config.authz
            assert backend.config.default == (name == default)
            assert backend.config.readonly == (name == "ojw")
            assert backend.enterprise_managed == (name != "ojw")
            assert backend.enterprise_da == (name == "dap")
    finally:
        await registry.close()


@pytest.mark.parametrize("prefix", ["wk_", "weknora_"])
async def test_registry_explicit_readonly_and_wrong_prefix(prefix):
    row = dict(id="weknora", id_prefix=prefix, base_url="https://example.org", default=True, readonly=True)
    registry = Registry.from_configs(parse_backends({"backends": [row]}))
    try:
        if prefix != "wk_":
            with pytest.raises(ConfigError):
                registry.enterprise_only()
        else:
            registry.enterprise_only()
            registry.default.capabilities["features"] = ["kbs.write", "ingest.url", "wiki.read"]
            assert registry.default.features == {"wiki.read"}
    finally:
        await registry.close()


def test_catalog_and_creation_are_scoped_by_provider(mixed):
    build, policy, wk = mixed
    owner = delegated()
    with build() as client:
        catalog = {row["id"]: row for row in client.get("/v1/backends", headers=owner).json()["items"]}
        assert {call["backend_id"] for call in calls(policy, "spaces")} == {"dap", "weknora"}
        assert "spaces" not in catalog["ojw"] and catalog["ojw"]["readonly"]
        assert catalog["dap"]["spaces"] == [{"space_id": "dap_default", "name": "Default"}]
        item = catalog["weknora"]
        assert item["spaces"] == [{"space_id": "wk_default", "name": "WeKnora", "backend_id": "weknora"}]
        assert item["config_schema"] == SCHEMA and item["settings_schema"] is None
        assert {"settings", "mineru.settings", "media.settings", "tools.da"}.isdisjoint(item["features"])
        assert "ingest.url" in item["features"] and "ingest.url" not in catalog["dap"]["features"]
        body = dict(backend="weknora", space_id="dap_default", name="example", description="synthetic",
                    config={**CONFIG, "owner": "operator_b"}, id="wk_other", tenant_id="org_b", shared=True)
        assert client.post("/v1/kbs", headers=owner, json=body).status_code == 403
        assert not wk.created
        response = client.post("/v1/kbs", headers=owner, json={**body, "space_id": "wk_default"})
        assert response.status_code == 201
        assert wk.created == [dict(name="example", description="synthetic", config=CONFIG)]
        assert response.json()["access"]["actions"] == ["read", "download", "upload", "update", "delete", "config"]
        assert response.json()["config"] == CONFIG
        registration = dict(backend_id="weknora", kb_id="wk_new", space_id="wk_default", name="example",
                            user_id="operator_a", tenant_id="org_a", group_id="org_a")
        assert calls(policy, "kbs") == [registration]


def test_top_level_chunk_parameters_and_implicit_space(mixed):
    build, policy, wk = mixed
    with build() as client:
        body = dict(backend="weknora", name="demo", chunk_size=800, chunk_overlap=80, config={"wiki_enabled": True})
        assert client.post("/v1/kbs", headers=delegated(), json=body).status_code == 201
        assert wk.created == [dict(name="demo", config=CONFIG)]
        assert calls(policy, "kbs")[0]["space_id"] == "wk_default"


def test_mismatched_space_response_fails_closed(mixed, monkeypatch):
    build, policy, wk = mixed
    handle = policy.handle

    def mismatched(request):
        if request.url.path.endswith("/spaces") and json.loads(request.content)["backend_id"] == "weknora":
            return httpx.Response(200, json={"items": [{"space_id": "demo", "name": "Demo", "backend_id": "dap"}]})
        return handle(request)

    monkeypatch.setattr(policy, "handle", mismatched)
    with build() as client:
        assert client.get("/v1/backends", headers=delegated()).status_code == 503
        body = dict(backend="weknora", name="demo", space_id="demo")
        assert client.post("/v1/kbs", headers=delegated(), json=body).status_code == 503
        assert not wk.created


def test_config_grant_and_restricted_metadata(mixed):
    build, policy, _ = mixed
    member = delegated("operator_b")
    policy.permissions[MEMBER, KB] = {"kb.configure"}
    with build() as client:
        for invalid in ([], {}, {"name": " "}, {"description": 1}, {"config": []}, {"space_id": "wk_default"},
                        {"chunk_size": 300}, {"owner": "operator_b"}):
            assert client.patch(LIBRARY, headers=member, json=invalid).status_code == 400
        config = {**CONFIG, "chunk_size": 600, "wiki_enabled": False}
        patch = dict(name=" updated ", description="updated", config=config)
        response = client.patch(LIBRARY, headers=member, json=patch)
        assert response.status_code == 200
        kb = response.json()
        assert kb["name"] == kb["description"] == "updated" and kb["config"] == config
        assert kb["features"] == ["kbs.write"] and kb["access"]["actions"] == ["config"]
        assert not kb["stats"] and client.get(f"{LIBRARY}/documents", headers=member).status_code == 404
        assert calls(policy, "kbs/rename") == [dict(kb_id=KB, name="updated", tenant_id="org_a", group_id="org_a",
                                                    user_id="operator_b")]
        policy.detached.add(HIDDEN)
        policy.permissions[MEMBER, KB].update(READ)
        assert client.get(LIBRARY, headers=member).json()["config"] == config
        policy.permissions[MEMBER, KB] = READ
        assert client.patch(LIBRARY, headers=member, json=patch).status_code == 404
        assert not client.get(LIBRARY, headers=member).json()["config"]
        assert len(calls(policy, "kbs/rename")) == 1


def test_upload_only_syncs_all_four_paths_and_rechecks_each_part(mixed):
    build, policy, wk = mixed
    member = delegated("operator_b")
    permissions = policy.permissions[MEMBER, KB] = {"kb.upload"}
    docs = f"{LIBRARY}/documents"
    with build() as client:
        kb = client.get(LIBRARY, headers=member).json()
        assert kb["features"] == ["ingest.file", "ingest.text", "ingest.url", "uploads"]
        assert kb["access"]["actions"] == ["upload"] and not (kb["stats"] or kb["config"] or kb["description"])
        assert client.get(docs, headers=member).status_code == 404
        assert client.get(DOCUMENT, headers=member).status_code == 404
        files = {"file": ("demo.md", b"sample")}
        form = {"folder_path": "demo", "process_overrides": "unused"}
        assert client.post(docs, headers=member, files=files, data=form).status_code == 201
        assert b"folder_path" in wk.ingested[0] and b"process_overrides" not in wk.ingested[0]
        duplicate = client.post(docs, headers=member, files=files)
        assert duplicate.status_code == 409 and HIDDEN not in duplicate.text
        for kind, data in (("text", dict(title="demo", text="sample", folder_path="demo")),
                           ("url", dict(url="https://example.org/demo"))):
            body = {**data, "kb_id": "dap_other", "dedupe": True}
            assert client.post(f"{docs}/{kind}", headers=member, json=body).status_code == 201
            assert wk.ingested[-1] == data
        body = dict(kb_id=KB, file_name="sample.md", file_size=4)
        response = client.post("/v1/uploads", headers=member, json={**body, "id": HIDDEN})
        assert response.status_code == 201 and wk.uploads[-1]["begin"] == body
        upload = f"/v1/uploads/{response.json()['upload_id']}"
        assert client.put(f"{upload}/parts/0", headers=member, content=b"demo").status_code == 200
        permissions.clear()
        assert client.put(f"{upload}/parts/0", headers=member, content=b"other").status_code == 404
        assert client.post(f"{upload}/complete", headers=member).status_code == 404
        permissions.add("kb.upload")
        assert client.post(f"{upload}/complete", headers=member).status_code == 201
        synced = calls(policy, "documents/sync")
        assert [body["items"][0]["doc_id"] for body in synced] == ["wk_documents", "wk_text", "wk_url", "wk_new"]
        assert all(body["kb_id"] == KB and body["user_id"] == "operator_b" for body in synced)


def tool_headers(client):
    sid = "engine:demo"
    binding = delegated("operator_b", session=sid, actor="agent:deepanalyze", engine_binding=True)
    assert client.put(f"/v1/trust/sessions/{sid}", headers=binding).status_code == 200
    return {**auth(KEY_ENV["DA"]), "X-Session-Id": sid, "X-Tenant-Id": "engine", "X-Kb-Scope": KB}


def test_read_download_update_and_delete_are_separate(mixed):
    build, policy, _ = mixed
    member = delegated("operator_b")
    policy.permissions[MEMBER, KB] = READ
    with build() as client:
        tool = tool_headers(client)
        kb = client.get(LIBRARY, headers=member).json()
        assert kb["access"]["actions"] == ["read"] and not kb["config"]
        assert {"ingest.url", "documents.file", "documents.reprocess", "documents.delete"}.isdisjoint(kb["features"])
        assert client.get(DOCUMENT, headers=member).status_code == 200
        assert client.get(f"{DOCUMENT}/file", headers=member).status_code == 404
        url = {"url": "https://example.org"}
        assert client.post(f"{LIBRARY}/documents/url", headers=member, json=url).status_code == 404
        assert client.post(f"{DOCUMENT}/reprocess", headers=member).status_code == 404
        assert client.delete(DOCUMENT, headers=member).status_code == 404
        policy.permissions[MEMBER, KB] = READ | {"kb.export"}
        assert client.get(f"{DOCUMENT}/file", headers=member).content.endswith(b"synthetic")
        policy.permissions[MEMBER, KB] = READ | {"kb.update"}
        detail = client.get(DOCUMENT, headers=member).json()
        assert detail["can_update"] and not detail["can_delete"] and not detail["can_download"]
        assert client.post(f"{DOCUMENT}/reprocess", headers=member).status_code == 200
        endpoint = "/v1/tools/reprocess_document"
        assert client.post(endpoint, headers=tool, json={"docId": DOC}).json()["status"] == "queued"
        assert client.post(f"{DOCUMENT}/cancel", headers=member).status_code == 404
        policy.detached.add(DOC)
        policy.grants[MEMBER, KB, DOC] = "reader"
        assert client.post(endpoint, headers=tool, json={"docId": DOC}).status_code == 404
        policy.permissions[MEMBER, KB] = READ | {"kb.remove_document"}
        assert client.delete(DOCUMENT, headers=member).status_code == 404
        policy.detached.clear()
        assert client.delete(DOCUMENT, headers=member).status_code == 204
        assert calls(policy, "documents/sync")[-1]["remove_ids"] == [DOC]
        assert (KB, DOC) not in policy.documents
        assert {call["action"] for call in calls(policy, "documents/mutable")} == {"update", "delete"}


def test_owner_sharing_cancellation_and_deletions(mixed):
    build, policy, wk = mixed
    owner, member = delegated(), delegated("operator_b")
    policy.permissions[MEMBER, KB] = READ | {"kb.configure", "kb.remove_document"}
    shares = f"{LIBRARY}/shares"
    folder = f"{LIBRARY}/folders?path=visible"
    change = dict(subject_type="user", subject_id="operator_b", role_id="viewer", version=1, remove=False)
    with build() as client:
        assert client.get(shares, headers=member).status_code == 404
        assert client.post(shares, headers=member, json=change).status_code == 404
        assert client.delete(folder, headers=member).status_code == 404
        assert client.delete(LIBRARY, headers=member).status_code == 404
        assert client.get(shares, headers=owner).json() == policy.share_options
        assert client.post(shares, headers=owner, json=change).json() == {"recorded": True}
        assert calls(policy, "shares/change")[-1]["kb_id"] == KB
        assert client.post(f"{DOCUMENT}/cancel", headers=owner).status_code == 200
        assert client.post(f"{LIBRARY}/profile/generate", headers=owner).status_code == 501
        assert client.put(f"{LIBRARY}/wiki/page", headers=owner, json={}).status_code == 501
        assert client.post(f"{DOCUMENT}/questions/regenerate", headers=owner).status_code == 501
        assert client.delete(folder, headers=owner).status_code == 204
        listed_folder = False
        for _, path, info in wk.calls:
            if path.endswith("/documents") and info["params"].get("folder") == "visible":
                listed_folder = True
        assert listed_folder
        assert calls(policy, "documents/sync")[-1]["remove_ids"] == [DOC]
        assert (KB, HIDDEN) in policy.documents and (KB, DOC) not in policy.documents
        assert client.delete(LIBRARY, headers=owner).status_code == 204
        assert calls(policy, "kbs/remove")[-1]["backend_id"] == "weknora" and KB not in policy.owners


def test_owner_only_writes_when_provider_advertises_optional_features(mixed, monkeypatch):
    build, policy, wk = mixed
    wk.features.extend(["wiki.write", "questions"])
    handle = wk.handle
    chunk = f"/v1/chunks/{DOC}-c0"
    wiki = f"{LIBRARY}/wiki/page"

    def optional(request):
        if request.url.path == chunk:
            return wk._json({"doc_id": DOC, "kb_id": KB})
        if request.method == "PUT" and request.url.path in {wiki, f"{chunk}/questions"}:
            return wk._json({"saved": True})
        return handle(request)

    monkeypatch.setattr(wk, "handle", optional)
    policy.permissions[MEMBER, KB] = READ | {"kb.update", "kb.configure"}
    with build() as client:
        for headers, expected in ((delegated("operator_b"), 404), (delegated(), 200)):
            assert client.get(f"{DOCUMENT}/chunks", headers=headers).status_code == 200
            for path in (wiki, f"{chunk}/questions"):
                assert client.put(path, headers=headers, json={"text": "sample"}).status_code == expected


def test_detached_documents_wiki_sources_and_single_document_grants(mixed):
    build, policy, wk = mixed
    member = delegated("operator_b")
    policy.permissions[MEMBER, KB] = READ
    policy.detached.add(HIDDEN)
    wk.pages["foreign"] = dict(wk.pages["mixed"], source_doc_ids=[DOC], sources=[{"id": HIDDEN}])
    with build() as client:
        listing = client.get(f"{LIBRARY}/documents", headers=member).json()
        assert listing["total"] == 1 and [row["id"] for row in listing["items"]] == [DOC]
        assert client.get(f"/v1/documents/{HIDDEN}", headers=member).status_code == 404
        folders = client.get(f"{LIBRARY}/folders", headers=member).json()
        assert folders["stats"]["documents"] == 1 and [f["path"] for f in folders["items"]] == ["visible"]
        kb = client.get(LIBRARY, headers=member).json()
        assert kb["stats"] == folders["stats"] and "wiki.read" not in kb["features"]
        search = client.post("/v1/search", headers=member, json={"query": "sample", "top_k": 2})
        assert "excluded" not in search.text and wk.top_k == [6]
        text, wiki = search.json()["items"]
        assert text["doc_id"] == DOC and text["anchor_id"] is None
        assert wiki["doc_id"] == "" and wiki["wiki_sources"] == [DOC] and wiki["wiki_slug"] == "entity/demo"
        assert client.get(f"{LIBRARY}/wiki/pages", headers=member).status_code == 404
        for slug, expected in (("entity/demo", 200), ("mixed", 404), ("linked", 404), ("empty", 404), ("foreign", 404)):
            response = client.get(f"{LIBRARY}/wiki/page", headers=member, params={"slug": slug})
            assert response.status_code == expected, slug
        policy.permissions.clear()
        policy.grants[MEMBER, KB, HIDDEN] = "reader"
        assert client.get(DOCUMENT, headers=member).status_code == 404
        assert client.get(f"/v1/documents/{HIDDEN}/file", headers=member).status_code == 200
        page = client.get(f"{LIBRARY}/documents", headers=member).json()
        assert page["total"] == 1 and page["items"][0]["id"] == HIDDEN


def test_tools_and_session_apply_the_same_live_document_policy(mixed):
    build, policy, wk = mixed
    member = delegated("operator_b")
    mcp = as_user(token("operator_b", "org_a"), KEY_ENV["MCP"])
    policy.permissions[MEMBER, KB] = READ
    policy.detached.add(HIDDEN)
    with build() as client:
        tool = tool_headers(client)
        selected = {"kbs": [{"kb_id": KB, "folder": {"path": "visible", "documents": 99}}]}
        saved = client.put(CONTEXT, headers=member, json=selected).json()
        assert saved["kbs"][0]["folder"]["documents"] == 1
        hidden = {"kbs": [{"kb_id": KB, "folder": {"path": "excluded"}}]}
        assert client.put(CONTEXT, headers=member, json=hidden).status_code == 404
        assert KB in _mcp(client, mcp, "list_knowledge_bases").text
        for method, args in (("search_knowledge", {"query": "sample"}), ("read_document", {"doc_id": DOC}),
                             ("show_source", {"doc_id": DOC, "chunk_seq": 1}),
                             ("read_wiki_page", {"kb_id": KB, "slug": "entity/demo"})):
            result = _mcp(client, mcp, method, **args)
            assert result.status_code == 200 and "visible" in result.text and "excluded" not in result.text, method
        for method in ("read_document", "show_source"):
            args = {"chunk_seq": 1} if method == "show_source" else {}
            assert _mcp(client, mcp, method, doc_id=HIDDEN, **args).status_code == 404
        query = {"query": "sample", "topK": 100}
        result = client.post("/v1/tools/kb_search", headers=tool, json=query)
        assert wk.top_k[-1] == 50 and "excluded" not in result.text
        assert result.json()[1]["sourceDocIds"] == [DOC]
        batch = client.post("/v1/tools/expand", headers=tool, json={"docIds": [HIDDEN, DOC]}).json()
        assert "error" in batch["results"][0] and batch["results"][1]["title"] == "visible"
        for method, body in (("wiki_browse", {"kbId": KB, "listDocuments": True}), ("doc_grep", {"pattern": "sample"})):
            result = client.post(f"/v1/tools/{method}", headers=tool, json=body)
            assert "visible" in result.text and "excluded" not in result.text
        policy.permissions[MEMBER, KB] = {"kb.upload"}
        assert client.get(CONTEXT, headers=member).json()["kbs"] == []
        assert client.put(CONTEXT, headers=member, json=selected).status_code == 404
        assert KB not in _mcp(client, mcp, "list_knowledge_bases").text
        assert "visible" not in _mcp(client, mcp, "search_knowledge", query="sample").text
        assert client.post("/v1/tools/kb_search", headers=tool, json=query).json()["results"] == []


def test_tenant_scope_and_foreign_document_references(mixed, monkeypatch):
    build, policy, wk = mixed
    owner = delegated()
    handle = wk.handle

    def mismatched(request):
        path = request.url.path
        if path == "/v1/search":
            hit = handle(request).json()["items"][0]
            return wk._json({"items": [dict(hit, anchor_id=f"{HIDDEN}:paragraph:0"), dict(hit, kb_id="wk_other"),
                                       dict(hit, doc_id="dap_d1"), dict(hit, doc_id="wk_other")]})
        if path == "/v1/documents/wk_other":
            return wk._json({"id": "wk_other", "kb_id": "wk_other_library"})
        if path.endswith("/chunks"):
            return wk._json({"items": [{"doc_id": HIDDEN, "anchor_id": None, "content": "excluded"}]})
        if path.endswith("/structure"):
            return wk._json({"anchors": [{"id": f"{HIDDEN}:paragraph:0"}]})
        if path.endswith("/documents/text"):
            return wk._json({"id": "wk_new", "kb_id": "wk_other_library"}, 201)
        return handle(request)

    with build() as client:
        for denied in (delegated(tenant="org_b"), delegated("operator_b")):
            assert client.get("/v1/kbs", headers=denied).json()["items"] == []
            assert client.get(LIBRARY, headers=denied).status_code == 404
            assert client.get(DOCUMENT, headers=denied).status_code == 404
            query = {"query": "sample", "kb_ids": [KB]}
            assert client.post("/v1/search", headers=denied, json=query).status_code == 403
        assert client.get(f"{DOCUMENT}/structure", headers=owner).json()["anchors"][0]["id"].startswith(DOC + ":")
        monkeypatch.setattr(wk, "handle", mismatched)
        assert client.post("/v1/search", headers=owner, json={"query": "sample"}).json()["items"] == []
        assert client.get(f"{DOCUMENT}/chunks", headers=owner).status_code == 404
        assert client.get(f"{DOCUMENT}/structure", headers=owner).status_code == 404
        assert client.post(f"{LIBRARY}/documents/text", headers=owner, json={"text": "sample"}).status_code == 404
        assert not calls(policy, "documents/sync")


def test_mixed_session_keeps_da_after_weknora_read_revocation(mixed):
    build, policy, wk = mixed
    member = delegated("operator_b")
    mcp = as_user(token("operator_b", "org_a"), KEY_ENV["MCP"])
    with build() as client:
        da = create(client)
        policy.permissions[MEMBER, da] = READ
        policy.permissions[MEMBER, KB] = READ | {"kb.upload"}
        selected = {"kbs": [{"kb_id": da}, {"kb_id": KB}]}
        assert client.put(CONTEXT, headers=member, json=selected).status_code == 200
        tool = {**tool_headers(client), "X-Kb-Scope": f"{da},{KB}"}
        for expected in ({da, KB}, {da}):
            context = client.get(CONTEXT, headers=member).json()
            assert {item["kb_id"] for item in context["kbs"]} == expected
            result = client.post("/v1/tools/kb_search", headers=tool, json={"query": "sample"})
            assert {item["kbId"] for item in result.json()} == expected
            listing = _mcp(client, mcp, "list_knowledge_bases").text
            assert da in listing and (KB in listing) == (KB in expected)
            policy.permissions[MEMBER, KB] = {"kb.upload"}
        assert len(wk.top_k) == 1


def _fail_search(monkeypatch, provider, status, error):
    handle = provider.handle

    def respond(request):
        if request.url.path == "/v1/search":
            return httpx.Response(status, json={"error": error})
        return handle(request)

    monkeypatch.setattr(provider, "handle", respond)


@pytest.mark.parametrize("status", [401, 429, 502])
def test_model_search_error_is_scrubbed_again(mixed, monkeypatch, status):
    build, _, wk = mixed
    # Synthetic documentation addresses (RFC 5737 and RFC 3849).
    ipv4 = str(IPv4Address((192 << 24) | (2 << 8) | 7))
    ipv6 = str(IPv6Address((0x2001 << 112) | (0x0DB8 << 96) | 7))
    key, token, other = (secrets.token_urlsafe() for _ in range(3))
    message = (f"向量检索模型调用失败：401 invalid_api_key\r\nBearer {key} sk-{token} api_key={other} "
               f"{ipv4}:8080 [{ipv6}]:8443 existingDocId={HIDDEN}\x00" + "x" * 400)
    error = dict(code="model_error", message=message, existingDocId=HIDDEN, extra=other)
    _fail_search(monkeypatch, wk, status, error)
    with build() as client:
        response = client.post("/v1/search", headers=delegated(), json={"query": "synthetic", "kb_ids": [KB]})
    assert response.status_code == status
    result = response.json()["error"]
    assert set(result) == {"message", "code", "backend"}
    assert result["code"] == "model_error" and result["backend"] == "weknora"
    assert "401 invalid_api_key" in result["message"] and len(result["message"]) == 300
    hidden = (key, token, other, ipv4, ipv6, "8080", "8443", HIDDEN, "\r", "\n", "\x00")
    assert all(value not in result["message"] for value in hidden)


@pytest.mark.parametrize("status,code,message", [
    (403, "model_error", HIDDEN), (404, "model_error", HIDDEN), (409, "duplicate", HIDDEN),
    (409, "model_error", HIDDEN), (500, "backend_error", "embedding failed " + HIDDEN),
    (502, "model_error", " \r\n"), (503, "model_error", {"message": HIDDEN}),
])
def test_enterprise_model_exceptions_do_not_expose_other_errors(mixed, monkeypatch, status, code, message):
    build, _, wk = mixed
    _fail_search(monkeypatch, wk, status, dict(code=code, message=message, existingDocId=HIDDEN))
    with build() as client:
        response = client.post("/v1/search", headers=delegated(), json={"query": "synthetic", "kb_ids": [KB]})
    missing = status in (403, 404)
    assert response.status_code == (404 if missing else status)
    assert response.json()["error"] == {
        "backend": "weknora",
        "code": "not_found" if missing else "backend_error",
        "message": "资源不存在" if missing else "知识后端未能完成此操作",
    }


def test_all_search_groups_keep_model_reasons(mixed, enterprise, monkeypatch):
    build, _, wk = mixed
    _, _, providers = enterprise
    _fail_search(monkeypatch, wk, 429, dict(code="model_error", message="embedding quota exceeded"))
    _fail_search(monkeypatch, providers["dap"], 502, dict(code="model_error", message="dimension mismatch"))
    with build() as client:
        kb = create(client)
        response = client.post("/v1/search", headers=delegated(), json={"query": "synthetic", "kb_ids": [KB, kb]})
    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "model_error"
    assert "embedding quota exceeded" in error["message"] and "dimension mismatch" in error["message"]


def test_visible_document_diagnostics_reach_list_and_detail(mixed):
    build, policy, wk = mixed
    policy.permissions[MEMBER, KB] = READ
    policy.detached.add(HIDDEN)
    diagnostics = dict(parse_status="failed", error_code="invalid_dimension", error_message="dimension mismatch",
                       summary_status="failed", summary_error="429 rate limit")
    wk.docs[DOC].update(diagnostics)
    wk.docs[HIDDEN].update(summary_error="hidden diagnostic")
    member = delegated("operator_b")
    with build() as client:
        listed = client.get(f"{LIBRARY}/documents", headers=member)
        detail = client.get(DOCUMENT, headers=member)
    assert "hidden diagnostic" not in listed.text and HIDDEN not in listed.text
    for doc in (listed.json()["items"][0], detail.json()):
        assert {key: doc[key] for key in diagnostics} == diagnostics


def test_tool_search_keeps_model_error_in_unavailable_kbs(mixed, monkeypatch):
    build, policy, wk = mixed
    policy.permissions[MEMBER, KB] = READ
    _fail_search(monkeypatch, wk, 429, dict(code="model_error", message=f"quota exceeded doc_id={HIDDEN}"))
    with build() as client:
        result = client.post("/v1/tools/kb_search", headers=tool_headers(client), json={"query": "synthetic"})
    assert result.status_code == 200 and HIDDEN not in result.text
    assert result.json()["unavailableKbs"][0]["code"] == "model_error"
    assert "quota exceeded" in result.json()["message"]
