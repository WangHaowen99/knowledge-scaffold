"""Opt-in pytest profiles; ordinary pytest runs continue to collect the full suite."""

from pathlib import Path


# Detailed feature and compatibility matrices run in the extended profile. The core
# profile keeps the main modeling path and representative checks listed below.
EXTENDED_GROUPS = {
    "solver-evaluation": (
        "deterministic_contract", "solver_contract_check", "solver_evaluator_contract",
        "solver_package_roundtrip", "package_evaluations", "flywheel", "flywheel_background",
        "flywheel_evaluation", "flywheel_feedback",
    ),
    "legacy-compatibility": ("api_compat", "project_metadata_compat", "node_names_and_levels"),
    "development-tools": (
        "dev_skill", "flowchart_model", "impact_diagrams", "drawio_structure_fixtures",
        "domain_extend_scripts", "domain_extend_pack", "script_argument_shape", "script_output",
        "script_descriptor", "script_verify", "script_contract_checker",
    ),
    "engine-adapters": (
        "jiuwen_engine", "claude_engine", "jiuwen_progress", "jiuwen_stream", "jiuwen_assets",
        "jiuwen_worker", "jiuwen_parallel_dispatch", "jiuwen_truncation", "claude_thinking_body",
        "v_jiuwen_cache_usage",
    ),
    "field-checkers": (
        "field_semantics", "checker_eval_alignment", "checker_data_source", "checker_relation_join",
        "checker_relation_name", "checker_mock_primary_key", "semantic_rules",
    ),
    "plugin-storage": ("pack_data", "pack_data_storage", "pack_project_settings"),
    "package-comparison": ("package_compare",),
    "configuration": (
        "model_context_presets", "personal_model_settings", "model_settings_deploy_view", "studio_and_settings",
    ),
    "flow-compatibility": ("report_reconcile", "conditional_need", "flow_split", "node_need"),
}
EXTENDED_FILES = {f"test_{name}.py" for group in EXTENDED_GROUPS.values() for name in group}

# Keep these feature smoke checks and known regressions in the default run.
CORE_FUNCTIONS = {
    "test_node_need.py": {"test_core_and_official_packs_declare_need_only"},
    "test_deterministic_contract.py": {
        "test_payload_rejects_excessive_depth_before_persistence",
        "test_provider_capability_table_matches_consumer_broker",
        "test_agent_proposal_does_not_bypass_handler_sandbox_check",
    },
    "test_solver_contract_check.py": {
        "test_ordinary_package_has_no_solver_gate", "test_valid_contract_only_needs_validation_after_publish",
    },
    "test_solver_evaluator_contract.py": {"test_valid_declarative_evaluator_has_no_problems"},
    "test_solver_package_roundtrip.py": {"test_v02_import_materializes_solver_contract_verbatim"},
    "test_package_evaluations.py": {
        "test_notification_requires_evaluation_service_identity",
        "test_notification_skips_user_login_and_trusts_only_the_service_token",
    },
    "test_flywheel.py": {"test_confirmed_optimization_imports_snapshots_and_hands_over_to_the_assistant"},
    "test_flywheel_background.py": {"test_without_a_delegation_background_starts_nothing"},
    "test_flywheel_evaluation.py": {"test_the_loop_runs_until_every_case_passes"},
    "test_flywheel_feedback.py": {"test_confirmed_feedback_is_optimized_and_published_without_an_evaluation"},
    "test_api_compat.py": {"test_health_stays_as_is", "test_legacy_project_paths_reach_v1_with_deprecation_headers"},
    "test_dev_skill.py": {"test_static_assets_only_use_reserved_addresses", "test_protocol_comes_from_backend_constants"},
    "test_flowchart_model.py": {"test_round_trip_keeps_model"},
    "test_domain_extend_scripts.py": {"test_writing_commands_need_their_lock"},
    "test_domain_extend_pack.py": {"test_pack_is_official_optional_and_passes_static_checks"},
    "test_pack_data.py": {"test_read_before_any_data"},
    "test_pack_data_storage.py": {"test_rollback_restores_versioned_data_but_keeps_independent_data"},
    "test_pack_project_settings.py": {"test_private_pack_cannot_claim_strong_declarations"},
    "test_package_compare.py": {"test_upload_rejects_bad_zip_and_path_traversal"},
    "test_jiuwen_assets.py": {
        "test_hooks_deny_resource_write_and_lock_edit", "test_hooks_restrict_writes_to_declared_scope",
    },
}


def is_extended(nodeid: str) -> bool:
    path, _, name = nodeid.partition("::")
    filename = Path(path).name
    function = name.split("[", 1)[0]
    return filename in EXTENDED_FILES and function not in CORE_FUNCTIONS.get(filename, ())


def pytest_addoption(parser):
    parser.addoption("--regression-profile", choices=("full", "core", "extended"), default="full",
                     help="full runs all tests; core and extended form disjoint subsets")


def pytest_collection_modifyitems(config, items):
    profile = config.getoption("--regression-profile")
    if profile == "full":
        return
    selected, deselected = [], []
    for item in items:
        bucket = selected if is_extended(item.nodeid) == (profile == "extended") else deselected
        bucket.append(item)
    items[:] = selected
    if deselected:
        config.hook.pytest_deselected(items=deselected)
