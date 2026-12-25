#!/usr/bin/env python3
"""operation 之间的调用关系：主操作、子操作与「可单独调用」。

唯一事实源是 operation 文档「# 与operation的关联」一节：

    - 被operation调用 > [[父operation]]          有值：本 operation 是子操作
    - 调用operation > [[子operation]]、[[...]]    有值：本 operation 是主操作（编排者）
    - 可单独调用 > 是 / 否                        只对子操作有意义，缺省为「否」

规则检查（ontology_checker.py）、脚本绑定规则（script_descriptor.py）与知识包导出
（operation frontmatter 的 uses.operations、operations/index.md 的目录行）共用本模块。仅依赖标准库。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# 同目录的兄弟脚本；后端经共享契约库加载时，由契约库解析到同一版本
import onto_metamodel as mm

RELATION_SECTION = "与operation的关联"
LEGACY_RELATION_SECTION = "与logic的关联"
LOGIC_SECTION = "逻辑描述"
STANDALONE_YES = "是"
STANDALONE_NO = "否"
OPERATION_DIRS = ("operation", "logic")  # logic 为旧目录兼容（ADR-0004）

_HEADING_RE = re.compile(r"^#{1,3}\s+(.+)")
_CALLEE_LINE_RE = re.compile(r"^\s*[-•]?\s*调用\s*operation\b", re.IGNORECASE)
_CALLER_LINE_RE = re.compile(r"^\s*[-•]?\s*被\s*operation\s*调用\b", re.IGNORECASE)
_NO_CALLER_RE = re.compile(r"^\s*[>＞:：]\s*(?:无|—|-)(?:$|[\s（(，,。；;])")
_STANDALONE_LINE_RE = re.compile(r"^\s*[-•]?\s*可单独调用\s*[>＞:：]\s*(.*)$")
_CALL_SITE_LINK_RE = re.compile(r"调用\[\[([^\]]+)\]\]逻辑文档")
_CALL_SITE_QUOTED_RE = re.compile(r'调用\s*"([^"]+)"\s*逻辑文档')
# 规范写法「不满足前提时终止流程并输出异常说明」（OPERATION_STYLE_GUIDE 前置校验）；排除「结束日期」这类字段名
_STOP_CONDITION_RE = re.compile(r"(终止|结束|停止)(?!日期|时间|日|时)|不再执行|跳过后续")
_DIVIDER_CELL_RE = re.compile(r":?-{3,}:?")
_EMPTY_PARAMETER_CELLS = {"", "无", "—", "-"}


@dataclass(frozen=True)
class OperationRelation:
    callers: tuple[str, ...] = ()  # 「被operation调用」声明的父 operation
    callees: tuple[str, ...] = ()  # 「调用operation」与逻辑描述调用点里的子 operation，按出现顺序
    standalone: str = ""  # 「可单独调用」原文取值；未声明为空串


def sections(markdown: str) -> dict[str, str]:
    """按 1~3 级标题切分章节；与 ontology_checker.extract_sections 同一口径。"""
    result: dict[str, str] = {}
    current = None
    buffer: list[str] = []
    for line in str(markdown or "").split("\n"):
        match = _HEADING_RE.match(line)
        if match:
            if current is not None:
                result[current] = "\n".join(buffer).strip()
            current = match.group(1).strip().rstrip("：:").strip()
            buffer = []
        elif current is not None:
            buffer.append(line)
    if current is not None:
        result[current] = "\n".join(buffer).strip()
    if LEGACY_RELATION_SECTION in result and RELATION_SECTION not in result:
        result[RELATION_SECTION] = result.pop(LEGACY_RELATION_SECTION)
    return result


def _link_stem(link) -> str:
    """链接（或链接内文）按元模型解析（onto_metamodel）；保留 `名称#锚点` 全名，由调用方按条目名解析。"""
    if isinstance(link, str):
        link = mm.parse_link_text(link)
    stem = link.full_name
    return "" if link.name in mm.EMPTY_TARGETS else stem


def _ordered_link_stems(text: str) -> list[str]:
    stems: list[str] = []
    for link in mm.parse_links(text):
        stem = _link_stem(link)
        if stem and stem not in stems:
            stems.append(stem)
    return stems


def link_stems(text: str) -> set[str]:
    """[[stem]] 目标集合：去掉别名、路径前缀与 .md 后缀，忽略「无」。"""
    return set(_ordered_link_stems(text))


def called_operation_stems(relation_section: str) -> set[str]:
    """「调用operation」行声明的子 operation。"""
    stems: set[str] = set()
    for line in relation_section.split("\n"):
        if _CALLEE_LINE_RE.match(line):
            stems |= link_stems(line)
    return stems


def caller_operation_stems(relation_section: str) -> set[str]:
    """「被operation调用」行声明的父 operation。"""
    stems: set[str] = set()
    for line in relation_section.split("\n"):
        if _CALLER_LINE_RE.match(line):
            stems |= link_stems(line)
    return stems


def sub_operation_call_sites(logic_text: str) -> list[str]:
    """逻辑描述中的子 operation 调用点（调用[[X]]逻辑文档），按出现顺序、保留重复。"""
    refs = _CALL_SITE_LINK_RE.findall(logic_text)
    refs += _CALL_SITE_QUOTED_RE.findall(logic_text)
    return refs


def parse_relation(markdown: str) -> OperationRelation:
    return _relation_from_sections(sections(markdown))


def _relation_from_sections(doc_sections: dict[str, str]) -> OperationRelation:
    relation_section = doc_sections.get(RELATION_SECTION, "")
    callers: list[str] = []
    callees: list[str] = []
    standalone = ""
    for line in relation_section.split("\n"):
        if _CALLEE_LINE_RE.match(line):
            callees += [stem for stem in _ordered_link_stems(line) if stem not in callees]
        elif _CALLER_LINE_RE.match(line):
            callers += [stem for stem in _ordered_link_stems(line) if stem not in callers]
        else:
            match = _STANDALONE_LINE_RE.match(line)
            if match:
                standalone = match.group(1).strip()
    for ref in sub_operation_call_sites(doc_sections.get(LOGIC_SECTION, "")):
        stem = _link_stem(ref)
        if stem and stem not in callees:
            callees.append(stem)
    return OperationRelation(tuple(callers), tuple(callees), standalone)


def standalone_flag(relation: OperationRelation) -> bool | None:
    """「可单独调用」：是 → True，否或未填 → False，其他取值 → None（规则检查报错）。"""
    value = relation.standalone
    if not value or value.startswith(STANDALONE_NO):
        return False
    if value.startswith(STANDALONE_YES):
        return True
    return None


def stops_before_call(parent_markdown: str, child: str) -> bool:
    """父 operation 的逻辑描述在第一次提到子 operation 之前有没有停止条件（输入检查、前置判断等）。

    有的话，子 operation 的结论依赖这些检查：单独执行它会跳过检查，结论可能和走完整流程不一致。
    按 `[[子operation]]` 第一次出现的位置算，「依次调用[[A]]、[[B]]逻辑文档」这类写法也能定位。
    """
    logic = sections(parent_markdown).get(LOGIC_SECTION, "")
    first = next((link.span[0] for link in mm.parse_links(logic) if child in (link.full_name, link.name)), None)
    return first is not None and bool(_STOP_CONDITION_RE.search(logic[:first]))


def load_operation_documents(ontology_dir: Path) -> dict[str, str]:
    """ontology/operation（含旧 ontology/logic）下的 operation 文档：文件名 → 原文。同名取先读到的。"""
    documents: dict[str, str] = {}
    for subdir in OPERATION_DIRS:
        directory = Path(ontology_dir) / subdir
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.md")):
            if path.name.lower() == "index.md" or path.stem in documents:
                continue
            try:
                documents[path.stem] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
    return documents


def relations_from_documents(documents: dict[str, str]) -> dict[str, OperationRelation]:
    return {key: parse_relation(text) for key, text in documents.items()}


def load_operation_relations(ontology_dir: Path) -> dict[str, OperationRelation]:
    return relations_from_documents(load_operation_documents(ontology_dir))


def parent_map(relations: dict[str, OperationRelation]) -> dict[str, set[str]]:
    """子 operation → 父 operation：「被operation调用」与父文档「调用operation」两边的声明取并集。"""
    parents: dict[str, set[str]] = {}
    for key, relation in relations.items():
        for callee in relation.callees:
            if callee != key:
                parents.setdefault(callee, set()).add(key)
        for caller in relation.callers:
            if caller != key:
                parents.setdefault(key, set()).add(caller)
    return parents


def _declares_no_caller(relation_section: str) -> bool:
    if relation_section.strip() == "无":
        return True
    for line in relation_section.splitlines():
        match = _CALLER_LINE_RE.match(line)
        if match and _NO_CALLER_RE.match(line[match.end():]):
            return True
    return False


def entry_operations(operations: dict[str, dict[str, str]]) -> set[str]:
    """从全量操作章节识别业务入口。缺少调用关系的孤立文档不能直接推定为入口。"""
    relations = {key: _relation_from_sections(doc) for key, doc in operations.items()}
    parents = parent_map(relations)
    called = {mm.resolve(name, operations) or name for name in parents}
    callers = {mm.resolve(name, operations) or name for names in parents.values() for name in names}
    entries = set()
    for key, relation in relations.items():
        if key in called:
            if standalone_flag(relation):
                entries.add(key)
        elif key in callers or _declares_no_caller(operations[key].get(RELATION_SECTION, "")):
            entries.add(key)
    return entries


def output_objects(doc_sections: dict[str, str], object_names: set[str]) -> set[str]:
    """「输出」章节和「输出数据的对象」行都声明输出，输入、支撑和逻辑中的引用不算。"""
    associated = "\n".join(line for line in doc_sections.get("与object的关联", "").splitlines()
                           if line.lstrip("-*• \t").startswith("输出数据的对象"))
    targets: set[str] = set()
    for link in mm.parse_links(doc_sections.get("输出", "") + "\n" + associated):
        target = mm.resolve(link, object_names)
        if target:
            targets.add(target)
    return targets


def ancestors(key: str, parents: dict[str, set[str]]) -> list[str]:
    """沿父 operation 逐层向上，近的在前；有环时每个 operation 只走一次。"""
    found: list[str] = []
    frontier = sorted(parents.get(key, ()))
    while frontier:
        next_frontier: list[str] = []
        for parent in frontier:
            if parent == key or parent in found:
                continue
            found.append(parent)
            next_frontier += sorted(parents.get(parent, ()))
        frontier = next_frontier
    return found


def index_row(
    key: str, body: str, parents: list[str], *, package_key: str = "", execution: str | None = None,
) -> str:
    """知识包操作目录（operations/index.md）的一行；规则检查按它估算目录大小。

    package_key 是包内 operation key（求解 operation 用 solver_key）；execution 不为 None 时
    追加 execution 列（包里有求解契约时整张表都有这一列）。
    """
    found = sections(body)
    inputs = "、".join(_parameter_names(found.get("输入", ""))) or "无"
    outputs = "、".join(_parameter_names(found.get("输出", ""))) or "无"
    if parents:
        outputs += "（" + "、".join(f"「{parent}」" for parent in parents) + "流程中的一步）"
    cells = [package_key or key, key, inputs, outputs]
    if execution is not None:
        cells.append(execution)
    return "| " + " | ".join(_index_cell(cell) for cell in cells) + " |\n"


def _parameter_names(section_text: str) -> list[str]:
    """operation 文档输入/输出表的「参数名称」列；没有这一列时取第一列。"""
    rows = [line.strip() for line in section_text.split("\n") if line.strip().startswith("|")]
    if len(rows) < 2:
        return []
    headers = [cell.strip() for cell in rows[0].strip("|").split("|")]
    column = headers.index("参数名称") if "参数名称" in headers else 0
    names: list[str] = []
    for row in rows[1:]:
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        if all(_DIVIDER_CELL_RE.fullmatch(cell.replace(" ", "")) for cell in cells if cell):
            continue
        name = cells[column] if column < len(cells) else ""
        if name not in _EMPTY_PARAMETER_CELLS and name not in names:
            names.append(name)
    return names


def _index_cell(text: str) -> str:
    return " ".join(str(text or "").split()).replace("|", "，")
