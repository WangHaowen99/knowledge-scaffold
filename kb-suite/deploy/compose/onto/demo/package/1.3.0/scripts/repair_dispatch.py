"""按用户所属片区派单给运行班组"""
from ontology_script_sdk import query, result


def run(user: str) -> dict:
    district = query("用户.所属片区", user=user)[0]
    team = query("运行班组.班组名称", district=district)[0]
    return result(team=team, respond_within_hours=2)
