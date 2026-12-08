"""Wiki page sources and the page graph around a centre (synthetic pages, fake database)."""

from __future__ import annotations


def _page(slug: str, out_links: list[str], in_links: list[str], page_type: str = "entity") -> dict:
    return {"slug": slug, "title": slug.split("/")[-1], "page_type": page_type, "out_links": out_links,
            "in_links": in_links}


# a hub with many links, and a quiet page with one neighbour each way
PAGES = {
    "entity/hub": _page("entity/hub", ["entity/a", "entity/b", "entity/c"], ["entity/a", "entity/b"]),
    "entity/a": _page("entity/a", ["entity/hub"], ["entity/hub"]),
    "entity/b": _page("entity/b", ["entity/hub"], ["entity/hub"]),
    "entity/c": _page("entity/c", [], ["entity/hub", "entity/quiet"]),
    "entity/quiet": _page("entity/quiet", ["entity/c"], ["entity/lone"]),
    "entity/lone": _page("entity/lone", ["entity/quiet"], []),
    "index": _page("index", ["entity/hub", "entity/quiet"], [], page_type="index"),
}


def _graph_handler(kind, sql, args):
    """Evaluates the graph query's filter and ordering over ``PAGES``."""

    if sql.startswith("SELECT out_links, in_links FROM wiki_pages"):
        page = PAGES.get(args[1])
        return {"out_links": page["out_links"], "in_links": page["in_links"]} if page else None
    if "FROM wiki_pages" in sql and kind == "fetch":
        _, limit, center, near = args
        rows = [
            {**p, "degree": len(p["in_links"]) + len(p["out_links"])}
            for p in PAGES.values()
            if p["page_type"] != "index" or p["slug"] == center
        ]
        rows.sort(key=lambda r: (r["slug"] != center, r["slug"] not in near, -r["degree"], r["slug"]))
        return rows[:limit]
    return None


def test_graph_puts_the_centre_and_its_neighbours_before_the_busiest_pages(api_client, fake_pool):
    fake_pool(_graph_handler)
    top = api_client.get("/v1/kbs/kb_demo/wiki/graph", params={"limit": 2}).json()
    assert [n["slug"] for n in top["nodes"]] == ["entity/hub", "entity/a"]

    centred = api_client.get("/v1/kbs/kb_demo/wiki/graph", params={"center": "entity/quiet", "limit": 4}).json()
    # the quiet page is outside the top 2 by degree; its neighbours come next, then the busiest page fills up
    assert [n["slug"] for n in centred["nodes"]] == ["entity/quiet", "entity/c", "entity/lone", "entity/hub"]
    assert {(e["source"], e["target"]) for e in centred["edges"]} == {
        ("entity/quiet", "entity/c"), ("entity/lone", "entity/quiet"), ("entity/hub", "entity/c"),
    }

    unknown = api_client.get("/v1/kbs/kb_demo/wiki/graph", params={"center": "entity/none", "limit": 2}).json()
    assert unknown == top


def test_graph_can_centre_the_index_page(api_client, fake_pool):
    fake_pool(_graph_handler)
    nodes = api_client.get("/v1/kbs/kb_demo/wiki/graph", params={"center": "index", "limit": 3}).json()["nodes"]
    assert [n["slug"] for n in nodes] == ["index", "entity/hub", "entity/quiet"]


def test_page_sources_carry_the_documents_folder(api_client, fake_pool):
    page = {
        "id": "wp_1",
        "kb_id": "kb_demo",
        "slug": "entity/pump",
        "title": "补水泵",
        "title_norm": "补水泵",
        "page_type": "entity",
        "content": "正文",
        "out_links": [],
        "in_links": [],
        "source_doc_ids": ["doc_a", "doc_b"],
    }

    def handler(kind, sql, args):
        if "FROM wiki_pages WHERE kb_id = $1 AND slug = $2" in sql:
            return page
        if "FROM documents" in sql:
            return [
                {"id": "doc_a", "title": "巡检要点", "file_name": "巡检要点.md", "folder_path": "/规程\一次网/"},
                {"id": "doc_b", "title": "说明", "file_name": "说明.txt", "folder_path": ""},
            ]
        if "FROM wiki_page_revisions" in sql:
            return []
        return None

    fake_pool(handler)
    sources = api_client.get("/v1/kbs/kb_demo/wiki/page", params={"slug": "entity/pump"}).json()["sources"]
    assert [(s["id"], s["folder_path"]) for s in sources] == [("doc_a", "规程/一次网"), ("doc_b", "")]
