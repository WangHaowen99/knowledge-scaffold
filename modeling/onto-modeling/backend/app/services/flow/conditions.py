"""按项目数据算的内核条件（ADR-0083）：流程节点出不出现、内核探针、提示规则注不注入。

条件名是内核给的固定集合，包只能引用、不能自己写判断（包代码不在内核里跑）。当前包括：

- `data_sources`：项目里有数据源资料（ADR-0104）；
- `materials_added`：上传了新资料，这一轮还没处理完；
- `schema_mode`：项目的对象来源是数据表（主线元数据 `schema_mode == "schema"`）；
- `schema_reconcile`：显式选了 schema free 模式（业务资料），并且项目里有表（「对照数据表」按必需出现）；
- `tables_present`：不是 schema 模式，并且项目里有表（没选过对象来源的旧项目，「对照数据表」按可选出现）；
- `schema_reconcile_done`：有对照结果，且结果按现在的对象来源算（「对照数据表」的完成判定）；
- `schema_reconciled`：有对照结果，且结果的指纹等于现在的（「对照数据表」的完成判定，按给的目录算：助手副本里算副本）；
- `deterministic_contract_verified`：至少一个启用的确定性契约通过当前修订验证，且静态检查无问题。

三处用法：

- 节点 `need: {when: <条件>}`（旧写法 `visible_if: <条件>`）：不满足时节点不在本项目的流程里（`apply`，`model.load_for` 调），
  连线、命令归属、钩子一起去掉，挂在它后面的节点改挂到它的上游；`need: {required_when, optional_when}` 同一处折算成
  required、optional（`need.fold`），都不成立时同样去掉；
- 探针 `{kernel: <条件>}`：完成判定用。工作区里的 flow_state 不认识，恒为否；后端经 `with_kernel_probes`
  包一层补上（`model.flow_state` 调）。探针定义不变，完成判定签名就不会随结果变；
- 提示规则 `visible_if: <条件>`：不满足时不注入（`packs/registry.prompt_rules`）。

`need: {when: activated}` 和探针 `{kernel: session_open, session: <路径>}` 按包声明的触发算（ADR-0091，`flow/activation.py`）。

条件节点的「这一轮不处理」（FL-03）：`end_round` 结束这一轮，节点隐藏，条件下次成立时重新出现。只有列在 `ROUND_ENDERS` 里的
条件能这样结束；按包触发的节点（`activated`）这一轮由包自己的状态文件管，不能从外面结束。
"""

from __future__ import annotations

import logging
from pathlib import Path

from . import activation
from .need import CONDITIONAL, REQUIRED_WHEN, WHEN, fold, need_kind, need_of, normalize_node, when_of

_log = logging.getLogger(__name__)


def _materials_added(root: Path) -> bool:
    return activation.materials_pending(root)


def _data_sources(root: Path) -> bool:
    """项目里有数据源资料（ADR-0104）：能力包按它决定提示规则、节点出不出现。"""
    folder = Path(root) / "resource"
    return folder.is_dir() and any(path.is_file() for path in folder.glob("*/*.datasource"))


def _end_materials_round(root: Path, reason: str) -> bool:
    return activation.end_materials_round(root, reason)


def _main_root(root: Path) -> Path:
    """助手副本中的契约状态按对应主线项目判断。"""
    from ...kernel.changesets import worktree

    return Path(worktree.main_root(Path(root)) or root)


def _schema_mode(root: Path) -> bool:
    from .. import schema_mode

    return schema_mode.is_schema(_main_root(root))


def _schema_reconcile(root: Path) -> bool:
    from .. import schema_mode

    main = _main_root(root)
    state = schema_mode.read(main)
    return state["explicit"] and state["mode"] == schema_mode.FREE and schema_mode.has_tables(main)


def _tables_present(root: Path) -> bool:
    from .. import schema_mode

    main = _main_root(root)
    return not schema_mode.is_schema(main) and schema_mode.has_tables(main)


def _schema_reconciled(root: Path) -> bool:
    from .. import schema_reconcile

    return schema_reconcile.is_current(root)


def _schema_reconcile_done(root: Path) -> bool:
    """「对照数据表」的完成判定：有对照结果，且结果是按现在的对象来源算的。过时与否交给 stale_on（改一个属性
    不该让已确认的对照变成没做完）；从「数据表」改成「业务资料」后，提取对象时留下的结果不算对照过。"""
    import json

    from .. import schema_mode

    try:
        result = json.loads((Path(root) / "reports" / "schema-reconcile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(result, dict) and result.get("mode") == schema_mode.read(root)["mode"]


def _deterministic_contract_verified(root: Path) -> bool:
    # 延迟导入，避免流程内核加载时反向初始化发布/Contract 服务。
    from .. import deterministic_contract

    return deterministic_contract.flow_complete(_main_root(root))


CONDITIONS = {
    activation.MATERIALS_ADDED: _materials_added,
    "data_sources": _data_sources,
    "schema_mode": _schema_mode,
    "schema_reconcile": _schema_reconcile,
    "tables_present": _tables_present,
    "schema_reconciled": _schema_reconciled,
    "schema_reconcile_done": _schema_reconcile_done,
    "deterministic_contract_verified": _deterministic_contract_verified,
}
# 条件名 → 结束这一轮（「这一轮不处理」），结束了返回 True、这一轮已经结束返回 False
ROUND_ENDERS: dict = {activation.MATERIALS_ADDED: _end_materials_round}


def holds(name: str, root: Path) -> bool:
    """条件成不成立；不认识的条件不成立（新版包引用了旧内核没有的条件：宁可不出现）。"""
    check = CONDITIONS.get(str(name or ""))
    if check is None:
        return False
    try:
        return bool(check(Path(root)))
    except Exception:  # noqa: BLE001 - 条件算不出来按不成立，不影响流程其余部分
        _log.warning("内核条件 %s 算不出来", name, exc_info=True)
        return False


def end_round(name: str, root: Path, reason: str = "") -> bool | None:
    """条件节点「这一轮不处理」：结束了 True，这一轮已经结束 False，这个条件不能这样结束 None。"""
    ender = ROUND_ENDERS.get(str(name or ""))
    return None if ender is None else bool(ender(Path(root), reason))


def _node_holds(condition: str, node: dict, flow: dict, root: Path) -> bool:
    if condition != "activated":
        return holds(condition, root)
    try:
        return activation.active(Path(root), node.get("pack"), flow)
    except Exception:  # noqa: BLE001 - 同 holds：算不出来按不成立
        _log.warning("节点 %s 的触发状态算不出来", node.get("id"), exc_info=True)
        return False


def folded(node: dict, root: Path, flow: dict | None = None):
    """节点在本项目的 need：required、optional、{when}（条件成立时），或 None（本项目不出现）。"""
    kind = need_kind(node)
    if kind == WHEN:
        return need_of(node) if _node_holds(when_of(node), node, flow or {}, root) else None
    if kind == CONDITIONAL:
        return fold(need_of(node), lambda name: _node_holds(name, node, flow or {}, root))
    return need_of(node)


def shown_need(node: dict, root: Path, flow: dict | None = None):
    """返回给前端的 need：只有 required、optional、{when}（前端不认没折算的写法）。{required_when, optional_when} 给折算结果，
    本项目不出现时按没成立的条件节点给 `{when: <required_when>}`。"""
    need = need_of(node)
    if need_kind(node) != CONDITIONAL:
        return need
    value = folded(node, root, flow)
    return {WHEN: need[REQUIRED_WHEN]} if value is None else value


def apply(flow: dict, root: Path) -> dict:
    """去掉本项目不出现的节点，按项目折算 {required_when, optional_when}；都没有时原样返回（不复制）。

    返回的流程多 `hidden_nodes`（去掉的）、`folded_needs`（折算的节点 → required|optional，写给助手副本的 flow-state.json），
    `flow_hash` 换成之后的摘要：节点集合、节点的 need 变了，推给前端的流程摘要也要变。"""
    nodes = flow.get("nodes") or []
    if not any(need_kind(node) in (WHEN, CONDITIONAL) for node in nodes):
        return flow
    hidden, needs = set(), {}
    for node in nodes:
        if need_kind(node) not in (WHEN, CONDITIONAL):
            continue
        value = folded(node, root, flow)
        if value is None:
            hidden.add(node["id"])
        elif need_kind(node) == CONDITIONAL:
            needs[node["id"]] = value
    if not hidden and not needs:
        return flow
    from .assemble import flow_hash

    upstream = {node["id"]: node.get("after") for node in nodes}

    def anchor(node_id):
        while node_id in hidden:
            node_id = upstream.get(node_id)
        return node_id

    kept = []
    for node in nodes:
        if node["id"] in hidden:
            continue
        if node["id"] in needs:
            # 旧字段按折算结果重新补齐：锁定旧 core 的 flow_state 读的是它们
            node = normalize_node({**node, "need": needs[node["id"]]})
        if node.get("after") in hidden:
            node = {**node, "after": anchor(node["after"])}
        kept.append(node)
    out = {**flow, "nodes": kept, "hidden_nodes": sorted(hidden)}
    if needs:
        out["folded_needs"] = needs
    out["edges"] = [edge for edge in flow.get("edges") or [] if not hidden & {edge.get("from"), edge.get("to")}]
    out["commands"] = {name: spec for name, spec in (flow.get("commands") or {}).items()
                       if not (isinstance(spec, dict) and spec.get("node") in hidden)}
    if flow.get("hooks"):
        out["hooks"] = [hook for hook in flow["hooks"] if hook.get("node") not in hidden]
    out["flow_hash"] = flow_hash(out)
    return out


def kernel_probes(flow: dict, root: Path) -> dict[str, bool]:
    """流程里 `{kernel: <条件>}` 探针的结果。"""
    return {name: _kernel_probe(spec, root) for name, spec in (flow.get("probes") or {}).items()
            if isinstance(spec, dict) and spec.get("kernel")}


def _kernel_probe(spec: dict, root: Path) -> bool:
    if spec["kernel"] != "session_open":
        return holds(spec["kernel"], root)
    try:
        return activation.session_open(Path(root), spec.get("session"))
    except Exception:  # noqa: BLE001 - 同 holds：算不出来按不成立
        _log.warning("探针 session_open 算不出来", exc_info=True)
        return False


def pending_probes(flow: dict, root: Path) -> dict[str, bool]:
    """报告待处理探针（`{pending: [...]}`）按平台这份 flow_state 算，锁定旧版本的项目也一样。

    旧版本在报告全文里找 `[ ]`，修复说明里写的「补 `[[ ]]` 包裹」也算成没处理：校验一直不算做完，建模的过期交不出去
    （实测：自主构建跑完，建议条推「刷新操作」）。"""
    declared = (flow.get("probes") or {}).items()
    specs = {name: spec for name, spec in declared if isinstance(spec, dict) and "pending" in spec}
    if not specs:
        return {}
    from ..packs import contracts

    judge = getattr(contracts.default().load("flow_state"), "has_pending", None)
    if judge is None:
        return {}
    return {name: bool(judge(Path(root), spec)) for name, spec in specs.items()}


class _WithKernelProbes:
    """本项目锁定版本的 flow_state 加上内核探针：会自己算探针的几个函数改成先补上内核探针，其余原样转过去。"""

    def __init__(self, module, root: Path):
        from ..packs import contracts

        # The completion guard also covers projects pinned to a core that only counts files.
        # Its sibling research checker must match the one producing the project's receipts.
        contracts.for_project(root).load("object_coverage").install_flow_checks(module.__dict__)
        self._module = module

    def __getattr__(self, name):
        return getattr(self._module, name)

    def evaluate(self, flow: dict, root: Path) -> dict:
        probes = self._module.evaluate(flow, root)
        probes.update(kernel_probes(flow, root))
        probes.update(pending_probes(flow, root))
        return probes

    def _probes(self, flow, root, probes):
        return self.evaluate(flow, root) if probes is None else probes

    def node_hits(self, flow: dict, root: Path, probes: dict | None = None) -> dict:
        return self._module.node_hits(flow, root, self._probes(flow, root, probes))

    def progress(self, flow: dict, root: Path, probes: dict | None = None) -> dict:
        return self._module.progress(flow, root, self._probes(flow, root, probes))

    def legacy_stage(self, flow: dict, root: Path, probes: dict | None = None) -> str:
        return self._module.legacy_stage(flow, root, self._probes(flow, root, probes))


def with_kernel_probes(module, root: Path):
    return _WithKernelProbes(module, root)
