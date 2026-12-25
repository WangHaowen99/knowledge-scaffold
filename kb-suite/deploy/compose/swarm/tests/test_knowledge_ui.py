"""Check the knowledge link bridge in both the wheel and source build layouts."""

import importlib.util
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "enterprise/knowledge_ui"
spec = importlib.util.spec_from_file_location("install_knowledge_ui", UI / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


@pytest.mark.parametrize("source", [True, False])
def test_ui_install_is_idempotent_and_keeps_the_original_scripts(tmp_path, source):
    index = tmp_path / "index.html"
    index.write_text('<html><head><script src="/app.js"></script></head><body></body></html>')
    for _ in range(2):
        installer.install(tmp_path, source=source)
    content = index.read_text()
    assert content.count('/app.js') == 1
    assert ('data-kb-enterprise src="/kb-citations.js"' in content) is source
    assets = tmp_path / "public" if source else tmp_path
    for name in ("kb-reader.js", "kb-reader.css", "kb-citations.js"):
        assert content.count('/' + name) == 1
        assert (assets / name).read_bytes() == (UI / name).read_bytes()


def test_unexpected_ui_layout_fails_the_build(tmp_path):
    (tmp_path / "index.html").write_text("<html></html>")
    with pytest.raises(ValueError):
        installer.install(tmp_path)


def test_source_install_marks_an_existing_citation_script_as_enterprise(tmp_path):
    index = tmp_path / "index.html"
    index.write_text('<html><head><script defer src="/kb-citations.js"></script></head></html>')
    installer.install(tmp_path, source=True)
    assert index.read_text().count('/kb-citations.js') == 1
    assert 'data-kb-enterprise src="/kb-citations.js"' in index.read_text()


def test_reader_assets_participate_in_enterprise_incremental_build(monkeypatch):
    image_spec = importlib.util.spec_from_file_location("images", UI.parent / "enterprise_images.py")
    images = importlib.util.module_from_spec(image_spec)
    image_spec.loader.exec_module(images)
    original = images.fingerprint("user-web")
    read = Path.read_bytes

    def changed(path):
        data = read(path)
        return data + b"\n" if path == UI / "kb-reader.js" else data

    monkeypatch.setattr(Path, "read_bytes", changed)
    assert images.fingerprint("user-web") != original
