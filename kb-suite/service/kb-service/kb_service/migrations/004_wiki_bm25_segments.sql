-- Wiki pages are long and written one at a time (generation, then the linking pass rewrites them all).
-- pg_search buffers recent writes in a mutable segment that every scored search re-indexes on the fly,
-- so a few hundred buffered pages cost each search tens of seconds; nothing flushes it below 1000 rows.
-- Write every page straight into a segment instead. One target segment keeps background merging working
-- for this small index: the default (one per CPU core) makes the target segment smaller than the
-- smallest merge layer on many-core hosts, and segments would then pile up.
ALTER INDEX wiki_pages_bm25 SET (mutable_segment_rows = 0, target_segment_count = 1);
REINDEX INDEX wiki_pages_bm25;
