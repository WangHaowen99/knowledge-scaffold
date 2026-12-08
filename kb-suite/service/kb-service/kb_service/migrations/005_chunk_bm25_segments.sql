-- Same as 004 for the chunk and question indexes: a buffered mutable segment is re-indexed by every scored
-- search, so a large reprocessing batch would slow every search down until 1000 rows pile up. Writes to
-- these tables are one statement per batch, so each batch becomes one segment and background merging
-- folds them together. Four target segments keep merging possible as the chunk index grows; the small
-- question index merges down to one.
ALTER INDEX chunks_bm25 SET (mutable_segment_rows = 0, target_segment_count = 4);
REINDEX INDEX chunks_bm25;
ALTER INDEX chunk_questions_bm25 SET (mutable_segment_rows = 0, target_segment_count = 1);
REINDEX INDEX chunk_questions_bm25;
