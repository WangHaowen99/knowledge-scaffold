"""build.py: deterministic output, the same content as the committed files, and the page check catching overflow."""

from __future__ import annotations

import io
from datetime import date
from pathlib import Path

import pytest
from docx import Document as open_docx
from openpyxl import load_workbook
from pypdf import PdfReader

import kb_content

FILES = Path(__file__).resolve().parents[1] / "files"


@pytest.fixture(scope="module")
def two_builds(kb_build, font_path):
    first = kb_build.render_all(kb_build.prepare_fonts(font_path, kb_build.charset()))
    second = kb_build.render_all(kb_build.prepare_fonts(font_path, kb_build.charset()))
    return first, second


def test_two_builds_give_the_same_bytes(two_builds):
    first, second = two_builds
    assert sorted(first) == sorted(second)
    for path, data in first.items():
        assert data == second[path], path


def _content(path: Path, data: bytes) -> object:
    """What a reader sees: page texts and properties, Word paragraphs, Excel cell values."""
    if path.suffix == ".pdf":
        reader = PdfReader(io.BytesIO(data))
        return [page.extract_text() for page in reader.pages], dict(reader.metadata)
    if path.suffix == ".docx":
        document = open_docx(io.BytesIO(data))
        return [p.text for p in document.paragraphs], document.core_properties.created
    book = load_workbook(io.BytesIO(data))
    return {sheet.title: [[cell.value for cell in row] for row in sheet.iter_rows()] for sheet in book.worksheets}


def test_a_build_has_the_content_of_the_committed_files(two_builds):
    built, _ = two_builds
    assert sorted(built) == sorted(path.relative_to(FILES) for path in FILES.rglob("*") if path.is_file())
    for path, data in built.items():
        assert _content(path, data) == _content(path, (FILES / path).read_bytes()), path


def test_an_overflowing_page_fails_the_build(kb_build, font_path):
    long = "补水泵按定压点压力启停。" * 400
    spec = kb_content.Document(folder="x", name="x.pdf", title="补水泵", issued=date(2025, 1, 1),
                               pages=(kb_content.page("补水泵", kb_content.p(long)),
                                      kb_content.page("补水泵", kb_content.p("补水泵"))))
    kb_build.register(kb_build.prepare_fonts(font_path, kb_build.charset()))
    with pytest.raises(kb_build.BuildError, match="pages"):
        kb_build.check_pdf(kb_build.render_pdf(spec), spec)


def test_a_font_missing_a_character_is_refused(kb_build, font_path):
    with pytest.raises(kb_build.BuildError, match="lacks"):
        kb_build.prepare_fonts(font_path, kb_build.charset() + "\U0001F600")


def test_documents_get_the_issue_date_and_nothing_of_today(kb_build, two_builds):
    built, _ = two_builds
    info = PdfReader(io.BytesIO(built[Path("运行规程/一次网/一次网运行调度规程（2025 修订）.pdf")])).metadata
    assert info["/CreationDate"].startswith("D:20250901")
    book = load_workbook(io.BytesIO(built[Path("设备手册/补水泵铭牌参数.xlsx")]))
    assert book.properties.modified.date() == date(2025, 10, 20)
