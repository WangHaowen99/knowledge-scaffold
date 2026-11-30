"""校核定压点设定压力的调整幅度"""
from ontology_script_sdk import query, result


def run(point: str, target: float, max_step: float = 0.02) -> dict:
    current = query("定压点.设定压力", point=point)[0]
    step = max(-max_step, min(max_step, target - current))
    return result(setpoint=round(current + step, 3), clipped=abs(target - current) > max_step)
