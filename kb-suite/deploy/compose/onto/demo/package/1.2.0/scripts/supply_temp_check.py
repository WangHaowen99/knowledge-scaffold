"""按室外温度曲线求二次网目标供水温度"""
from ontology_script_sdk import query, result

CURVE = [(-15, 60.0), (-5, 52.0), (5, 44.0), (10, 40.0)]


def run(station: str, outdoor: float) -> dict:
    target = CURVE[-1][1]
    for (t1, s1), (t2, s2) in zip(CURVE, CURVE[1:]):
        if t1 <= outdoor <= t2:
            target = s1 + (s2 - s1) * (outdoor - t1) / (t2 - t1)
    current = query("二次网.供水温度", station=station)[-1]
    return result(supply_target=round(target, 1), deviation=round(current - target, 1))
