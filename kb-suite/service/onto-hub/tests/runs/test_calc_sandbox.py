"""The calc evidence says where the script actually ran (consumer-agent/v1 §7 ``effective``)."""

from onto_hub.evidence.store import calc_record

CONFIGURED = {"mode": "jiuwenbox", "network": "off", "files": "read_only_package", "timeout_s": 30}


def _calc(runtime):
    return calc_record(path="scripts/calc_loss_rate.py", version="1.3.0", elapsed_ms=400, ok=True,
                       arguments={"makeup_total": 446.4, "circulation_total": 31920}, output={"loss_rate": 1.4},
                       source="script", runtime=runtime)


def test_a_fallback_to_a_local_process_is_not_called_a_sandbox():
    effective = {"mode": "local", "network": "on", "files": "workspace", "reason": "数据源是数据网关"}
    record = _calc({"sandbox": {**CONFIGURED, "effective": effective}})
    assert record["sub"].startswith("本地运行")
    assert record["detail"]["sandbox"] == {"network": "on", "files": "workspace", "timeout_s": 30, "mode": "local",
                                           "reason": "数据源是数据网关"}


def test_an_adapter_without_effective_is_taken_at_its_word():
    assert _calc({"sandbox": CONFIGURED})["sub"].startswith("沙箱运行")


def test_a_printed_json_output_is_kept_as_keys_and_values():
    record = calc_record(path="scripts/calc_loss_rate.py", version="1.3.0", elapsed_ms=100, ok=True,
                         arguments={"makeup_total": 403.0}, output='{"loss_rate": 1.26}\n', source="", runtime={})
    assert record["detail"]["output"] == {"loss_rate": 1.26}
    assert calc_record(path="x.py", version="1", elapsed_ms=1, ok=True, arguments={}, output="1.26 ok", source="",
                       runtime={})["detail"]["output"] == "1.26 ok"
