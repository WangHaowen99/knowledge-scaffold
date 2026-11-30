"""补水量平衡：补水泵补水量与补水箱液位变化对比"""
from ontology_script_sdk import query, result


def run(station: str, day: str, tolerance: float = 0.05) -> dict:
    makeup = sum(query("补水泵.小时补水量", station=station, day=day))
    levels = query("补水箱.液位", station=station, day=day)
    volume = query("补水箱.容积", station=station)[0]
    drop = (levels[0] - levels[-1]) * volume if levels else 0.0
    gap = abs(makeup - drop) / makeup if makeup else 0.0
    return result(makeup=round(makeup, 1), balance_gap=round(gap, 3), ok=gap <= tolerance)
