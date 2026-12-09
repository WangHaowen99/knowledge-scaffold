"""Synthetic checks that regression profiles preserve coverage and fail visibly."""

from types import SimpleNamespace

import pytest

from tests import regression_profile as profiles


@pytest.mark.parametrize("nodeid", [
    "tests/test_autobuild_run.py::test_pause_then_stop_at_safe_point_then_convert",
    "tests/test_deterministic_sandbox_output.py::test_full_output_byte_limit_is_explicit[utf8-limit]",
    "tests/test_extensions_artifacts.py::test_extensions_nav_lists_kernel_pages_then_enabled_plugin_pages",
    "tests/test_flow_activation.py::test_pack_tool_builds_it_and_user_upload_passes",
    "tests/test_flow_confine.py::test_local_check_reports_a_bad_confine",
    "tests/test_i1_merge.py::test_i1_command_entries_are_blocked_during_a_run",
    "tests/test_node_need.py::test_core_and_official_packs_declare_need_only",
    "tests/test_plugin_pages_and_files.py::test_custom_page_joins_the_nav_and_opens_like_an_editor",
    "tests/test_ownership.py::test_content_is_owner_only[synthetic]",
    "tests/test_guard_bypass.py::test_guard_bypass_resource[synthetic]",
    "tests/test_merge_compat.py::test_legacy_merge_preserves_linked_sparse_worktree",
    "tests/test_synthetic_new_feature.py::test_new_case",
])
def test_core_keeps_regressions_guards_and_new_tests(nodeid):
    assert not profiles.is_extended(nodeid)


def test_profiles_partition_items_and_notify_pytest_about_deselection():
    nodeids = (
        "tests/test_ownership.py::test_content_is_owner_only[synthetic]",
        "tests/test_node_need.py::test_core_and_official_packs_declare_need_only",
        "tests/test_node_need.py::test_every_mapping_row[synthetic]",
        "tests/test_flywheel.py::test_parse_suggestions_counts_rows_and_names_categories",
    )
    items = [SimpleNamespace(nodeid=nodeid) for nodeid in nodeids]
    partitions = {}
    for profile in ("full", "core", "extended"):
        deselected = []
        config = SimpleNamespace(getoption=lambda _, value=profile: value,
                                 hook=SimpleNamespace(pytest_deselected=lambda items: deselected.extend(items)))
        selected = list(items)
        profiles.pytest_collection_modifyitems(config, selected)
        partitions[profile] = {item.nodeid for item in selected}
        assert len(selected) + len(deselected) == len(items)
    core = partitions.get("core")
    extended = partitions.get("extended")
    full = partitions.get("full")
    assert core is not None and extended is not None and full is not None
    assert not core & extended
    assert core | extended == full


def test_profile_manifest_references_existing_tests():
    from pathlib import Path
    import ast

    root = Path(__file__).parent
    for filename in profiles.EXTENDED_FILES:
        path = root / filename
        assert path.is_file(), filename
        functions = {node.name for node in ast.parse(path.read_text(encoding="utf-8")).body
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assert profiles.CORE_FUNCTIONS.get(filename, set()) <= functions, filename
