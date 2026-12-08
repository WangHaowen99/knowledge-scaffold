"""Synthetic native cleanup receipts survive restart and vanish only after a complete upstream scan."""
from weknora_adapter.deletions import Deletions


def test_receipts_survive_restart_and_keep_other_bases_isolated(tmp_path):
    state = Deletions(str(tmp_path))
    state.accept("synthetic-kb-a", ["synthetic-a", "synthetic-b"])
    state.accept("synthetic-kb-b", ["synthetic-c"])
    restored = Deletions(str(tmp_path))
    assert restored.visible("synthetic-kb-a", [{"id": "synthetic-a"}, {"id": "synthetic-visible"}]) == [{"id": "synthetic-visible"}]
    assert restored.contains("synthetic-a")
    assert not restored.contains("synthetic-b")
    assert restored.contains("synthetic-c")
    restored.visible("synthetic-kb-a", [])
    assert not restored.has_kb("synthetic-kb-a")
    restored.drop_kb("synthetic-kb-b")
    assert not Deletions(str(tmp_path)).contains("synthetic-c")
