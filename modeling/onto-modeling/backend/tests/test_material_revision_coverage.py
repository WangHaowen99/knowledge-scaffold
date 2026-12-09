"""Synthetic checks for coverage invalidation and explicit preview failures."""

from app.services import material_text, research_view


def test_replaced_material_is_not_read_until_matching_revision_is_analysed(tmp_path, monkeypatch):
    monkeypatch.setattr(material_text, "extract", lambda *args: {"status": "ok", "segments": [{"text": "Synthetic"}]})
    path = tmp_path / "resource/others/source_demo.md"
    report = tmp_path / "research/report_demo.md"
    path.parent.mkdir(parents=True)
    report.parent.mkdir(parents=True)
    path.write_text("Synthetic first revision", encoding="utf-8")
    report.write_text("resource/others/source_demo.md", encoding="utf-8")
    parsed = {"texts": {"research/report_demo.md": report.read_text(encoding="utf-8")}}
    from hashlib import sha256
    class Review:
        inputs = {"resource/others/source_demo.md": sha256(path.read_bytes()).hexdigest()[:16]}
        @classmethod
        def load_review(cls, root):
            return {"inputs": cls.inputs}
        @staticmethod
        def file_revision(source):
            return sha256(source.read_bytes()).hexdigest()[:16]
    monkeypatch.setattr(research_view, "_script", lambda *args: Review)
    assert research_view._read_current(tmp_path, tmp_path, parsed, "resource/others/source_demo.md")
    path.write_text("Synthetic second revision", encoding="utf-8")
    assert not research_view._read_current(tmp_path, tmp_path, parsed, "resource/others/source_demo.md")
    Review.inputs["resource/others/source_demo.md"] = Review.file_revision(path)
    assert research_view._read_current(tmp_path, tmp_path, parsed, "resource/others/source_demo.md")


def test_mentioned_unsupported_material_is_never_counted_as_read(tmp_path, monkeypatch):
    monkeypatch.setattr(material_text, "extract", lambda *args: {"status": "unverifiable", "segments": [], "reason": "No text"})
    parsed = {"texts": {"research/report.md": "resource/others/synthetic.png 未读取"}}
    assert not research_view._read_current(tmp_path, tmp_path, parsed, "resource/others/synthetic.png")


def test_failed_extractor_explains_why_preview_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(material_text, "extract", lambda *args: {
        "status": "unverifiable", "reason": "Synthetic parser size limit", "segments": [],
    })
    response = material_text.blocks(tmp_path, "resource/others/source_demo.txt")
    assert response["readable"] is False
    assert response["reason"] == "Synthetic parser size limit"
