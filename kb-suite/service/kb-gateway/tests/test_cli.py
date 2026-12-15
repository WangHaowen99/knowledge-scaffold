"""Synthetic keys only; bootstrap never needs a backend or database."""

import logging
from pathlib import Path

import pytest

from kb_gateway.cli import KEY_NAMES, bootstrap, main


def read_keys(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)


def test_bootstrap_is_idempotent_and_does_not_print_keys(tmp_path: Path, capsys) -> None:
    output = tmp_path / "keys.env"
    assert bootstrap(output) == 3
    first = output.read_bytes()
    keys = read_keys(output)
    assert set(keys) == set(KEY_NAMES)
    assert all(len(value) >= 32 for value in keys.values())
    assert len(set(keys.values())) == 3
    assert bootstrap(output) == 0
    assert output.read_bytes() == first
    assert capsys.readouterr().out == ""


def test_bootstrap_preserves_existing_keys_and_other_configuration(tmp_path: Path) -> None:
    output = tmp_path / "keys.env"
    output.write_text("# synthetic fixture\nKBS_PLUGIN_KEY=synthetic-plugin\nOTHER=value\n", encoding="utf-8")
    assert bootstrap(output) == 2
    assert read_keys(output)["KBS_PLUGIN_KEY"] == "synthetic-plugin"
    assert read_keys(output)["OTHER"] == "value"
    assert "# synthetic fixture" in output.read_text(encoding="utf-8")


def test_rotation_is_explicit(tmp_path: Path) -> None:
    output = tmp_path / "keys.env"
    bootstrap(output)
    before = read_keys(output)
    assert bootstrap(output, rotate=True) == 3
    after = read_keys(output)
    assert all(before[name] != after[name] for name in KEY_NAMES)


def test_duplicate_key_assignments_are_rejected_without_changes(tmp_path: Path) -> None:
    output = tmp_path / "keys.env"
    content = "KBS_PLUGIN_KEY=synthetic-a\nKBS_PLUGIN_KEY=synthetic-b\n"
    output.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        bootstrap(output)
    assert output.read_text(encoding="utf-8") == content


def test_directory_is_not_a_key_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="regular file"):
        bootstrap(tmp_path)


def test_main_reports_counts_without_changing_host_logging(tmp_path: Path, monkeypatch, caplog, capsys) -> None:
    output = tmp_path / "keys.env"
    monkeypatch.setattr("sys.argv", ["kb-gateway", "bootstrap", "--out", str(output)])
    root = logging.getLogger()
    with caplog.at_level(logging.ERROR):
        before = (root.level, root.handlers[:], root.filters[:], root.disabled)
        main()
        main()
        assert (root.level, root.handlers, root.filters, root.disabled) == before
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "Gateway service key initialization complete; 3 keys created or rotated.",
        "Gateway service key initialization complete; 0 keys created or rotated.",
    ]
    assert captured.out == ""
    assert not caplog.records
    assert all(value not in captured.err for value in read_keys(output).values())


def test_failed_main_does_not_report_success(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["kb-gateway", "bootstrap", "--out", str(tmp_path)])
    with pytest.raises(ValueError, match="regular file"):
        main()
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""
