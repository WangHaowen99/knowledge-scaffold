"""出水硬度超标时提示再生"""
from ontology_script_sdk import query, result


def run(device: str, limit: float = 0.03) -> dict:
    hardness = query("软化水设备.出水硬度", device=device)[-1]
    return result(hardness=hardness, hardness_ok=hardness <= limit, regenerate=hardness > limit)
