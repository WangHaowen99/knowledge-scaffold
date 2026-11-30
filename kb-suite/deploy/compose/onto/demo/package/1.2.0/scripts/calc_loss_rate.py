"""失水率 = 小时补水量 ÷ 循环水量 × 100%"""
from ontology_script_sdk import query, result


def run(station: str, day: str, report_line: float = 1.0, leak_line: float = 2.0) -> dict:
    makeup = query("补水泵.小时补水量", station=station, day=day)
    circ = query("一次网.循环水量", station=station, day=day)
    rate = round(sum(makeup) / sum(circ) * 100, 2)
    return result(loss_rate=rate, over_report=rate > report_line, over_leak=rate > leak_line)
