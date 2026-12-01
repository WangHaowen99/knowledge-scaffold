import pathlib
from importlib import resources


def _migrations() -> dict[str, str]:
    return {
        p.name: p.read_text(encoding="utf-8")
        for p in resources.files("kb_service.migrations").iterdir()
        if p.name.endswith(".sql")
    }


def test_wiki_bm25_writes_skip_the_mutable_segment():
    # a buffered mutable segment is re-indexed by every scored search: long wiki pages made it take seconds
    sql = _migrations()["004_wiki_bm25_segments.sql"]
    assert "ALTER INDEX wiki_pages_bm25 SET (mutable_segment_rows = 0, target_segment_count = 1)" in sql
    assert "REINDEX INDEX wiki_pages_bm25" in sql


def test_migrations_apply_in_name_order_after_the_index_exists():
    names = sorted(_migrations())
    created = next(n for n, sql in _migrations().items() if "CREATE INDEX wiki_pages_bm25" in sql)
    assert names.index(created) < names.index("004_wiki_bm25_segments.sql")


def test_chunk_and_question_bm25_writes_skip_the_mutable_segment():
    sql = _migrations()["005_chunk_bm25_segments.sql"]
    assert "ALTER INDEX chunks_bm25 SET (mutable_segment_rows = 0, target_segment_count = 4)" in sql
    assert "ALTER INDEX chunk_questions_bm25 SET (mutable_segment_rows = 0, target_segment_count = 1)" in sql
    assert "REINDEX INDEX chunks_bm25" in sql and "REINDEX INDEX chunk_questions_bm25" in sql


def test_bm25_tables_are_written_one_statement_per_batch():
    # each statement writes its own BM25 segment once buffering is off: no per-row executemany on them
    import kb_service

    root = pathlib.Path(kb_service.__file__).parent
    for path in root.rglob("*.py"):
        assert "executemany(" not in path.read_text(encoding="utf-8"), path
