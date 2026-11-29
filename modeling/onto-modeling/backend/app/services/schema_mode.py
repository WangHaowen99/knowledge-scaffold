"""项目的对象来源：schema 模式（一张表一个对象）与 schema free 模式（对象从业务资料来）。

存在项目元数据 `.onto-web.json` 的 `schema_mode` 里，取值 `schema` / `free`。没有这个字段的旧项目按 `free` 处理、
`explicit=False`。只能从 schema 改成 free（只是放宽规则）；free 改成 schema 只在主线还没有任何对象文档时允许，
反方向要删对象（设计 schema-modes.md 第 1、8 节）。

助手副本里没有元数据文件，一律映射回主线读（同 `session_host.injection.goal_hint`）。
"""

from __future__ import annotations

import json
from pathlib import Path

SCHEMA = "schema"
FREE = "free"
MODES = (SCHEMA, FREE)


def of_meta(meta: dict | None) -> dict:
    """元数据 → {mode, explicit}：没写或写了不认识的值按 free，explicit 为假。"""
    value = (meta or {}).get("schema_mode") if isinstance(meta, dict) else None
    if value in MODES:
        return {"mode": value, "explicit": True}
    return {"mode": FREE, "explicit": False}


def _main(root: Path) -> Path:
    from ..kernel.changesets import worktree

    return Path(worktree.main_root(Path(root)) or root)


def main_meta(root: Path) -> dict | None:
    """主线元数据；读不到（不是项目工作区）时为 None。"""
    from .workspace.layout import META_FILE

    try:
        meta = json.loads((_main(root) / META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def read(root: Path) -> dict:
    """按主线元数据读 {mode, explicit}；读不到按旧项目处理。"""
    return of_meta(main_meta(root))


def is_schema(root: Path) -> bool:
    return read(root)["mode"] == SCHEMA


# 后端在临时目录里跑工作区检查脚本时（合入门禁、飞轮检查），目录里没有 `.onto/run/flow-state.json`，
# 用这个环境变量把模式带过去；取值同 `schema_reconcile.project_mode` 认的 schema / free / legacy
CHECKER_ENV = "ONTO_SCHEMA_MODE"
LEGACY = "legacy"


def checker_env_value(root: Path) -> str:
    """旧项目（没设置）是 legacy：新检查对它只报警告。"""
    state = read(root)
    return state["mode"] if state["explicit"] else LEGACY


def has_objects(root: Path) -> bool:
    """主线 `ontology/object/` 下有没有对象文档（index.md 是目录页，不算）。"""
    folder = _main(root) / "ontology" / "object"
    return folder.is_dir() and any(doc.is_file() and doc.name != "index.md" for doc in folder.glob("*.md"))


def switchable_to(mode: str, root: Path) -> str | None:
    """当前生效值 mode 能改成哪个：schema 恒能改成 free；free 只在没有对象时能改成 schema。"""
    if mode == SCHEMA:
        return FREE
    return None if has_objects(root) else SCHEMA


def allowed(current: dict, target: str, root: Path) -> bool:
    """从 current（{mode, explicit}）改成 target 是否允许：同值幂等（旧项目写成 free 变成显式），其余看 switchable_to。"""
    return target == current["mode"] or switchable_to(current["mode"], root) == target


def view(meta: dict | None, root: Path) -> dict:
    """GET/PUT schema-mode 的返回：{mode, explicit, switchable_to}。"""
    current = of_meta(meta)
    return {**current, "switchable_to": switchable_to(current["mode"], root)}


def has_tables(root: Path) -> bool:
    """项目里有没有表：资料区有用途为 schema 的资料，或者有数据源资料（`resource/*/*.datasource`）。"""
    folder = _main(root) / "resource"
    if not folder.is_dir():
        return False
    if any(path.is_file() for path in folder.glob("*/*.datasource")):
        return True
    try:
        directives = json.loads((folder / "materials.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(directives, dict):
        return False
    return any(isinstance(directive, dict) and directive.get("purpose") == "schema"
               and (_main(root) / str(rel)).is_file()
               for rel, directive in directives.items())
