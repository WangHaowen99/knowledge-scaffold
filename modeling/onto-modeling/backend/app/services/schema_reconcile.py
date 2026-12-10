"""对照数据表（设计 schema-modes 第 3、5 节，附录「第二批共用契约」）：对照结果、用户决定、缺数据清单。

对照引擎只有一份，在工作区脚本 `workspace-toolkit/scripts/schema_reconcile.py`（只用标准库），这里按项目锁定的 core 版本
加载同一份（`packs.contracts.module_for`，装配目录里的文件按清单核对，对不上退回镜像版本）；锁定的旧版本还没有对照引擎时
用镜像版本。脚本提供：

- `scan(root) -> dict`：现算对照结果（契约格式），不写文件；
- `fingerprint(root) -> str`：表与对象的指纹，和结果里的 `fingerprint` 比，不一样就是过期；
- `write_report(root, result)`：写 `reports/schema-reconcile.*`；
- `set_decisions(root, items, by)`：写 `reports/schema-decisions.json`，不合法时抛 ValueError。

内核只读结果文件（FL-01 notices、P-18），用户决定经 P-19 写进主线；发布检查（PB-01）的缺数据清单现算，不看结果文件。
内核条件 `schema_reconciled`（「对照数据表」的完成判定）：有结果，且结果的指纹等于现在的（`is_current`）。

脚本按工作区里的 `.onto/run/flow-state.json` 认对象来源，主线目录里不一定有（写在助手副本里）：脚本的函数收 `mode` 时，
内核把主线元数据里的 {mode, explicit} 带过去（`_call`）。
"""

from __future__ import annotations

import inspect
import json
import logging
from pathlib import Path
from types import ModuleType

_log = logging.getLogger(__name__)

SCRIPT = "schema_reconcile"
RESULT_REL = "reports/schema-reconcile.json"
REPORT_REL = "reports/schema-reconcile.md"
DECISIONS_REL = "reports/schema-decisions.json"
REPORT_GLOB = "schema-reconcile.*"
DECISION_VALUES = ("technical", "ignored")
MISSING_DATA = "missing_data"
PENDING = "pending"
_FUNCTIONS = ("scan", "fingerprint", "write_report", "set_decisions")


class Unavailable(RuntimeError):
    """对照引擎加载不了（镜像里也没有，或缺函数）。"""


def module(root: Path) -> ModuleType:
    """本项目锁定版本的对照引擎；锁定的旧版本没有 `_FUNCTIONS` 时用镜像版本。"""
    from .packs import contracts

    candidates = []
    try:
        candidates.append(contracts.module_for(Path(root), SCRIPT))
    except ImportError:
        pass
    try:
        candidates.append(contracts.default().load(SCRIPT))
    except ImportError:
        pass
    for candidate in candidates:
        if all(callable(getattr(candidate, name, None)) for name in _FUNCTIONS):
            return candidate
    raise Unavailable("对照引擎不可用")


def _main(root: Path) -> Path:
    from ..kernel.changesets import worktree

    return Path(worktree.main_root(Path(root)) or root)


def object_save_errors(root: Path, rel_path: str, content: str) -> list[str]:
    """数据表模式保存已有对象时，用共享对照规则检查待保存正文。"""
    from . import schema_mode
    from .packs import contracts

    path = Path(rel_path)
    if path.parent.as_posix() != "ontology/object" or path.suffix != ".md" or not schema_mode.is_schema(root):
        return []
    try:
        engine = contracts.module_for(root, SCRIPT)
        check = getattr(engine, "check_object_draft", None)
        # 旧项目锁定的 core 没有草稿检查入口时，沿用镜像里的同一份规则。
        if not callable(check):
            check = contracts.default().load(SCRIPT).check_object_draft
        return check(root, path.stem, content)
    except (ImportError, OSError, ValueError):
        return ["数据表对应检查未完成，请确认数据表及其 Sheet 范围后重试"]


def _call(engine: ModuleType, name: str, root: Path):
    """调脚本的 scan、fingerprint：收 `mode` 时带上主线元数据里的对象来源。"""
    from . import schema_mode

    func = getattr(engine, name)
    try:
        takes_mode = "mode" in inspect.signature(func).parameters
    except (TypeError, ValueError):
        takes_mode = False
    return func(root, mode=schema_mode.read(root)) if takes_mode else func(root)


def scan(root: Path) -> dict:
    """按主线现算对照结果。"""
    root = _main(root)
    return _call(module(root), "scan", root)


def _read_at(root: Path) -> dict | None:
    try:
        data = json.loads((Path(root) / RESULT_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None
    return data


def read_result(root: Path) -> dict | None:
    """主线上的对照结果；没有、读不出、格式不对时 None。"""
    return _read_at(_main(root))


def is_current(root: Path) -> bool:
    """root 里（主线或助手副本）有对照结果，且指纹等于现在的。算不出来按否。"""
    result = _read_at(Path(root))
    if result is None or not result.get("fingerprint"):
        return False
    return str(result["fingerprint"]) == _call(module(Path(root)), "fingerprint", Path(root))


def _count(result: dict, key: str, *, field: str = "reason") -> int:
    counts = result.get("counts") if isinstance(result.get("counts"), dict) else {}
    value = counts.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return sum(1 for item in result["items"] if isinstance(item, dict) and item.get(field) == key)


def view(root: Path) -> dict:
    """P-18：{available, stale, result}。没有结果文件时 available=false；指纹算不出来按没过期。"""
    result = read_result(root)
    if result is None:
        return {"available": False, "stale": False, "result": None}
    try:
        main = _main(root)
        stale = str(result.get("fingerprint") or "") != _call(module(main), "fingerprint", main)
    except Exception:  # noqa: BLE001 - 指纹算不出来不影响看结果
        _log.warning("对照结果的指纹算不出来", exc_info=True)
        stale = False
    return {"available": True, "stale": stale, "result": result}


def missing_data(root: Path) -> dict | None:
    """PB-01 数据绑定一项的缺数据清单 {count, items}：现算（不看结果文件是否过期）；算不出来时 None（省略这个字段）。"""
    try:
        result = scan(root)
        items = [item for item in result.get("items") or [] if isinstance(item, dict) and item.get("reason") == MISSING_DATA]
    except Exception:  # noqa: BLE001 - 缺数据清单不挡发布
        _log.warning("发布检查算缺数据清单失败", exc_info=True)
        return None
    return {"count": len(items), "items": items}


def notices(root: Path, *, required_done: bool) -> list[dict]:
    """FL-01 的对照提示按主线结果生成；没有结果文件时不提示。schema 模式没有对照这一步，结果里的缺数据（助手记下的）照样提示。"""
    result = read_result(root)
    if result is None:
        return []
    out = []
    missing = _count(result, MISSING_DATA)
    if missing > 0:
        out.append({"kind": "missing_data", "count": missing, "text": f"缺 {missing} 项数据",
                    "actions": [{"label": "查看", "type": "dialog", "dialog": "missing_data"},
                                {"label": "导出清单", "type": "export", "export": "missing_data"},
                                {"label": "去发布", "type": "navigate", "page": "publish"}]})
    pending = _count(result, PENDING)
    if pending > 0:
        out.append({"kind": "reconcile_pending", "count": pending, "text": f"{pending} 项待判断",
                    "actions": [{"label": "处理", "type": "dialog", "dialog": "schema_reconcile"}]})
    mismatch = _count(result, "mismatch", field="category")
    if mismatch > 0:
        out.append({"kind": "reconcile_mismatch", "count": mismatch, "text": f"{mismatch} 项对不上",
                    "actions": [{"label": "查看", "type": "dialog", "dialog": "schema_reconcile", "tab": "mismatch"}]})
    return out


def check_items(items) -> list[dict]:
    """P-19 的 items：[{id: 非空字符串, value: technical|ignored|null}]；不合法抛 ValueError（说明哪一项）。"""
    if not isinstance(items, list) or not items:
        raise ValueError("items 要是非空列表")
    out = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            raise ValueError(f"第 {index + 1} 项缺少 id")
        if "value" not in item or (item["value"] is not None and item["value"] not in DECISION_VALUES):
            raise ValueError(f"第 {index + 1} 项的 value 只能是 technical、ignored 或 null")
        out.append({"id": item["id"].strip(), "value": item["value"]})
    return out


def refresh(manager, project_id: str, author: str = "") -> dict:
    """按当前主线重新生成对照报告，供用户继续逐项处理。"""
    from ..kernel.writepath import ChangeTx, Origin

    with ChangeTx(manager, project_id, Origin("web", author), summary="更新数据表对照结果") as tx:
        root = tx.root
        tx.touch(RESULT_REL, REPORT_REL)
        engine = module(root)
        engine.write_report(root, _call(engine, "scan", root))
        tx.commit("web: 更新数据表对照结果")
        return view(root)


def decide(manager, project_id: str, items: list[dict], author: str = "") -> dict:
    """P-19：写用户决定、按新决定重算并重写对照结果，在主线提交一次（提交说明写明是用户决定）。

    写入走 ChangeTx（项目锁、写入范围、出错回滚、`workspace.changed`）。set_decisions 不合法时抛 ValueError，什么都不留。"""
    from ..kernel.writepath import ChangeTx, Origin

    root = manager.project_root(project_id)
    engine = module(root)
    reports = root / "reports"
    with ChangeTx(manager, project_id, Origin("web", author), summary="对照数据表：用户决定") as tx:
        before = {f"reports/{path.name}" for path in reports.glob(REPORT_GLOB)} if reports.is_dir() else set()
        tx.touch(DECISIONS_REL, RESULT_REL, *sorted(before))
        engine.set_decisions(root, items, "user")
        engine.write_report(root, scan(root))
        after = {f"reports/{path.name}" for path in reports.glob(REPORT_GLOB)} - before - {RESULT_REL}
        if after:
            tx.touch(*sorted(after))
        # id 来自请求：压掉空白（换行会变成提交说明里的 trailer），截短
        labels = "、".join(f"{' '.join(item['id'].split())[:60]}={item['value'] or '撤销'}" for item in items[:5])
        more = f" 等 {len(items)} 项" if len(items) > 5 else ""
        by = f" by {author}" if author else ""
        tx.commit(f"web: 对照数据表 用户决定 {labels}{more}{by}")
    return view(root)
