import pytest

from onto_hub.registry import versioning as v


def test_first_release_is_1_0_0():
    assert v.next_release([]) == "1.0.0"


def test_release_bumps_minor_and_resets_patch():
    assert v.next_release(["1.0.0", "1.2.0"]) == "1.3.0"
    assert v.next_release(["1.2.0", "1.2.1"]) == "1.3.0"


def test_revision_bumps_patch_of_its_line():
    assert v.next_revision("1.3.0", ["1.2.0", "1.3.0"]) == "1.3.1"
    assert v.next_revision("1.3.0", ["1.3.0", "1.3.1"]) == "1.3.2"
    assert v.next_revision("1.3.1", ["1.3.0", "1.3.1", "1.4.0"]) == "1.3.2"


def test_ordering_is_numeric_not_textual():
    assert v.latest(["1.9.0", "1.10.0", "1.2.0"]) == "1.10.0"
    assert v.descending(["1.2.0", "1.10.0", "1.3.1"]) == ["1.10.0", "1.3.1", "1.2.0"]
    assert v.previous("1.3.0", ["1.2.0", "1.2.1", "1.3.0"]) == "1.2.1"


@pytest.mark.parametrize("bad", ["1.2", "v1.2.0", "01.2.0", "1.2.0-rc1", "../1.0.0", ""])
def test_bad_numbers_are_rejected(bad):
    assert not v.is_version(bad)
    with pytest.raises(ValueError):
        v.parse(bad)
