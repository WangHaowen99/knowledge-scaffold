"""统计补水泵启停频次，超限时建议切换备用泵"""
from ontology_script_sdk import query, result


def run(station: str, day: str, limit: float = 6.0) -> dict:
    states = query("补水泵.运行状态", station=station, day=day)
    starts = sum(1 for a, b in zip(states, states[1:]) if a != "运行" and b == "运行")
    hours = max(1, sum(1 for s in states if s == "运行") / 60)
    rate = round(starts / hours, 1)
    return result(start_rate=rate, switch=rate > limit)
