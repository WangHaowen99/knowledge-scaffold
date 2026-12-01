#!/usr/bin/env python3
"""语义检查里按写法就能判定的部分，校验时先由本脚本查（VALIDATION_BOUNDARIES「语义检查里由脚本查的部分」）。

起因：语义检查的检查项里，有几项的判据本来就是写死的匹配条件——参数名在逻辑描述里出没出现、同名属性的
「取值：」「单位：」「公式」是否相同、哪个操作输出了哪个对象。交给模型更慢、每次结果不一样，还和规则检查重复报。

查出的问题记进语义检查的问题目录（部分名 script），和模型查出的问题合并成同一份语义报告：不挡校验完成与发布，
按置信度分组让用户选。所以不放进 ontology_checker.py——那份还用于提交检查、存版本、数据飞轮，语义类提示不该到那里。

另外四项先由脚本筛出候选、再交给模型判断（候选清单写进问题目录）：
- 输入参数使用、输出可推导性：参数名称、别名、对应列名都没在逻辑描述里出现的（输出是调用的子操作的输出时不算）。
  只按字面找，逻辑里用集合名或换了说法时也会列出，真实项目上按字面直接报的误报太多，所以只当候选。
- 关联对象数据支撑：已有外键、中间对象或两端同表的关系不用再判；两端都绑了数据表、缺关联字段的由规则检查报。
- 字段引用：操作里引号、反引号标出的词，能对上某个属性、取值或条目名的不用再判。

子命令：
    scan --dir D [--files 名称…] [--base 版本]   查一遍：问题记进 D/script.jsonl，候选写进 D/candidates.json，
                                                  标 script 部分做完。只查改动模式要带 --base（改动前的版本），
                                                  改动前就有的问题不记。
    candidates --dir D --check 检查项             打印给模型判断的候选
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unicodedata
from collections import defaultdict
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import onto_metamodel as mm  # noqa: E402
import ontology_checker as oc  # noqa: E402
import semantic_issues as si  # noqa: E402

CANDIDATES_FILE = 'candidates.json'
INPUT_CHECK = '输入参数使用'
OUTPUT_CHECK = '输出可推导性'
RELATION_CHECK = '关联对象数据支撑'
FIELD_CHECK = '字段引用'
CANDIDATE_CHECKS = (INPUT_CHECK, OUTPUT_CHECK, RELATION_CHECK, FIELD_CHECK)
CANDIDATE_LIMIT = 200
EXAMPLE_LIMIT = 3

_PLACEHOLDER = re.compile(r'^\s*(\{.*\}|无|-|—|n/a)?\s*$', re.IGNORECASE)
_PAREN = re.compile(r'[（(]([^（）()]*)[）)]')
_FENCE = re.compile(r'```.*?```', re.S)
_INLINE_CODE = re.compile(r'`[^`\n]*`')
_FIELD_ACCESS = re.compile(r'\[\[([^\[\]\n]+?)\]\]\.([^\s.=!<>;,()（）、，；：\[\]"`]+)')
_ALL_INPUTS = re.compile(r'全部输入|所有输入|上述输入|以上输入|全部参数|所有参数')
_RELATION_LINE = re.compile(r'^\s*[-*]?\s*(输入|输出|支撑)数据的对象')
_STATE_NAME = re.compile(r'状态|阶段')
_IDENTIFIER_NAME = re.compile(r'(?:id|ID|Id|编号|编码|代码|代号|单号)$')
_ENUM = re.compile(r'取值\s*[：:]\s*([^；;]+)')
_UNIT = re.compile(r'单位\s*[：:]\s*([^；;]+)')
_FORMULA = re.compile(r'公式\s*[=＝:：]\s*=?\s*([^；;]+)')
_ASSIGNMENT = re.compile(r'^\s*[^=<>!：:]+?\s*=\s*([^=].*)$')
_NOT_FORMULA_PREFIX = ('取值', '单位', '派生', '非库字段', '文本保留', '混合标识')
_FORMULA_SPLIT = re.compile(r'[\s+\-*/×÷()（）,，、<>=%]+')
_FUNCTIONS = {'sum', 'avg', 'count', 'max', 'min', 'round', 'abs', 'if', 'case', 'when', 'then', 'else', 'end',
              '求和', '平均', '计数', '合计'}
_FULLWIDTH_NOTE = re.compile(r'（[^（）]*）')
_EXPRESSION = re.compile(r'^[\w\u4e00-\u9fff\s+\-*/×÷().,%\[\]]+$')
_ARITHMETIC = re.compile(r'[+\-*/×÷]')
_FUNCTION_CALL = re.compile(r'[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*\s*(?=[(（])')
_QUOTED = re.compile(r'「([^「」\n]{1,30})」|"([^"\n]{1,30})"|“([^“”\n]{1,30})”|`([^`\n]{1,30})`')
_REVISION = re.compile(r'^[\w./~^@{}-]+$')
_NUMBER_LIKE = re.compile(r'[\d.%]+')
_NOT_A_FIELD = re.compile(r'[=<>/\\.\s]')

# 写作风格（OPERATION_STYLE_GUIDE 一～四）
_KEYWORD = re.compile(r'(?<![A-Za-z_])(if|then|else|and|or|not|exists|loop|prior)(?![A-Za-z_])', re.IGNORECASE)
_CONDITION = re.compile(r'(?<![A-Za-z_])(if|then|else)(?![A-Za-z_])|若|如果', re.IGNORECASE)
_CN_COMPARE = re.compile(r'大于等于|小于等于|不等于|不少于|不多于|不低于|不高于|大于|小于|等于')
_COLLOQUIAL = re.compile(r'先看|再看|不够的话|够的话|可能|大概|估计|尽量|通常|一些')
_LIST_MARK = re.compile(r'^(?:[-*•]|\d+[.)、．])\s*')
_BRANCH_START = re.compile(r'^(?:else\s+if|elif|if)(?![A-Za-z_])|^(?:否则若|否则如果|若|如果)', re.IGNORECASE)
_INLINE_NEST = re.compile(r'(?<![A-Za-z_])then\s+if(?![A-Za-z_])|则\s*若', re.IGNORECASE)
NESTING_LIMIT = 3


def _emit(text: str) -> None:
    output = logging.Logger('semantic_rules', logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info(text)


# ---- 文本工具 ----


def _norm(text: str) -> str:
    """比对口径：NFKC、去掉全部空白、英文字母不区分大小写。"""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or '')).lower()


def _clean_cell(value: str) -> str:
    return re.sub(r'\[\[|\]\]|`|\*\*', '', value or '').strip()


def _filled(value: str) -> bool:
    return not _PLACEHOLDER.match(value or '')


def _logic(doc) -> str:
    return doc.sections.get('逻辑描述', '')


def _prose(text: str) -> str:
    """去掉代码块和行内代码：写作风格只查叙述，不查代码。"""
    return _INLINE_CODE.sub(' ', _FENCE.sub(' ', text or ''))


def _snippet(line: str) -> str:
    line = line.strip()
    return line if len(line) <= 40 else line[:40] + '…'


def _examples(lines: list[str]) -> str:
    shown = '；'.join(f'「{_snippet(line)}」' for line in lines[:EXAMPLE_LIMIT])
    more = f' 等 {len(lines)} 处' if len(lines) > EXAMPLE_LIMIT else ''
    return shown + more


KEY = '_key'


def _issue(severity: str, category: str, file: str, message: str, confidence: str, evidence: str = '',
           key: str = '') -> dict:
    """key：只查改动模式比对改动前后用的稳定标识；message 里列了示例的问题，示例多一处不算新问题。"""
    item = {'severity': severity, 'category': category, 'file': file, 'message': message, 'confidence': confidence,
            KEY: f'{category}|{file}|{key or message}'}
    if evidence:
        item['evidence'] = evidence
    return item


# ---- 名称索引 ----


def _attribute_names(row: dict) -> set[str]:
    names = {row.get('中文名称', ''), row.get('英文名称', '')}
    names |= set(oc._field_alias_tokens(row.get('属性别名', '')))
    return {_norm(name) for name in names if _filled(name)}


def _object_names(doc) -> set[str]:
    """一个对象全部属性的中文名、英文名、别名（比对口径）。"""
    names: set[str] = set()
    for row in doc.attribute_rows:
        names |= _attribute_names(row)
    return names


def _object_aliases(doc) -> set[str]:
    names = {doc.path.stem}
    names |= set(oc._field_alias_tokens(doc.sections.get('对象别名', '')))
    return {_norm(name) for name in names if _filled(name)}


def _attribute_index(docs: dict) -> dict[str, set[str]]:
    """属性的任一名称 → 同一属性的全部名称：参数写中文名、逻辑里写英文列名时也算出现。"""
    index: dict[str, set[str]] = defaultdict(set)
    for doc in docs.values():
        if doc.doc_type != 'object':
            continue
        for row in doc.attribute_rows:
            names = _attribute_names(row)
            for name in names:
                index[name] |= names
    return index


def _objects(docs: dict) -> dict:
    return {stem: doc for stem, doc in docs.items() if doc.doc_type == 'object'}


def _linked_objects(text: str, docs: dict) -> list[str]:
    found = []
    for link in mm.parse_links(text):
        stem = mm.resolve(link, docs)
        if stem and docs[stem].doc_type == 'object' and stem not in found:
            found.append(stem)
    return found


def _table_backed(doc) -> bool:
    first = oc._source_first_line(doc)
    return bool(first) and not oc._declares_none(first)


# ---- 操作：参数、输出对象 ----


def _param_variants(row: dict, index: dict) -> set[str]:
    """参数在逻辑里可能的写法：参数名、去掉括注的名称、括注里的名称、输入源里的字段、同一属性的其他名称。"""
    name = _clean_cell(row.get('参数名称', ''))
    variants = {name, _PAREN.sub('', name)}
    variants |= {part for inner in _PAREN.findall(name) for part in re.split(r'[,，、/]', inner)}
    variants |= {match.group(2) for match in _FIELD_ACCESS.finditer(row.get('输入源', ''))}
    normalized = {_norm(item) for item in variants if _filled(item)}
    for item in list(normalized):
        normalized |= index.get(item, set())
    return {item for item in normalized if item}


def _params(rows: list) -> list[dict]:
    return [row for row in rows if _filled(_clean_cell(row.get('参数名称', '')))]


def _sub_operation_outputs(doc, docs: dict, index: dict) -> set[str]:
    """逻辑里调用的子操作输出的参数：编排型操作的输出常由子操作产出，名字不出现在本操作的逻辑里。"""
    names: set[str] = set()
    for ref in oc._extract_sub_operation_refs(_logic(doc)):
        stem = mm.resolve(ref, docs)
        if stem and docs[stem].doc_type == 'operation':
            for row in _params(docs[stem].output_rows):
                names |= _param_variants(row, index)
    return names


def _mentioned(text: str, row: dict, index: dict) -> bool:
    return any(variant in text for variant in _param_variants(row, index))


def parameter_candidates(doc, docs: dict, index: dict) -> dict:
    """{输入参数使用: [...], 输出可推导性: [...]}：名称、别名、对应列名都没在逻辑描述里出现的参数。

    只按字面找，逻辑里用集合名（如「原始输入数据」）或换了说法时也会列出来，所以只当候选交给模型判断。
    输出参数是逻辑里调用的子操作的输出时不列。
    """
    logic = _logic(doc)
    if not logic.strip():
        return {}  # 缺逻辑描述由规则检查报
    text, found = _norm(logic), {}
    if not _ALL_INPUTS.search(logic):
        found[INPUT_CHECK] = [_clean_cell(row['参数名称']) for row in _params(doc.input_rows)
                              if not _mentioned(text, row, index)]
    produced = _sub_operation_outputs(doc, docs, index)
    found[OUTPUT_CHECK] = [_clean_cell(row['参数名称']) for row in _params(doc.output_rows)
                           if not _mentioned(text, row, index) and not _param_variants(row, index) & produced]
    return {check: names for check, names in found.items() if names}


def _relation_line(doc, kind: str) -> str:
    lines = []
    for line in doc.sections.get('与object的关联', '').splitlines():
        match = _RELATION_LINE.match(line)
        if match and match.group(1) == kind:
            lines.append(line)
    return '\n'.join(lines)


def check_output_objects(doc, docs: dict) -> list[dict]:
    """「输出数据的对象」列了，逻辑描述里却一次都没提到的对象。"""
    logic = _logic(doc)
    if not logic.strip():
        return []
    text = _norm(logic)
    mentioned = set(_linked_objects(logic, docs))
    issues = []
    for stem in _linked_objects(_relation_line(doc, '输出'), docs):
        if stem in mentioned or any(alias in text for alias in _object_aliases(docs[stem])):
            continue
        issues.append(_issue('警告', '对象关联不合理', oc._rel(doc),
                             f'[[{stem}]] 列在「输出数据的对象」里，逻辑描述却没有提到它，看不出这个操作改了它', 'high',
                             '「逻辑描述」里没有这个对象的链接、名称或别名'))
    return issues


# ---- 操作：写作风格 ----


def _style_lines(doc) -> list[str]:
    return [line for line in _prose(_logic(doc)).splitlines() if line.strip()]


def _has_uppercase_keyword(line: str) -> bool:
    if not _CONDITION.search(line):
        return False
    return any(match.group(1) != match.group(1).lower() for match in _KEYWORD.finditer(line))


def _uppercase_keywords(lines: list[str]) -> list[str]:
    return [line for line in lines if _has_uppercase_keyword(line)]


def _nesting_depth(lines: list[str]) -> tuple[int, str]:
    """按缩进数判断条件的嵌套层数；同一行里「then if」「则若」再加一层。"""
    stack: list[int] = []
    deepest, where = 0, ''
    for line in lines:
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip())
        body = _LIST_MARK.sub('', expanded.strip())
        if not _BRANCH_START.match(body):
            continue
        while stack and stack[-1] >= indent:
            stack.pop()
        stack.append(indent)
        depth = len(stack) + len(_INLINE_NEST.findall(body))
        if depth > deepest:
            deepest, where = depth, line
    return deepest, where


def check_style(doc) -> list[dict]:
    """写作风格里按写法能判的四条：关键字大小写、中文比较词、嵌套层数、口语词。示例混进规则仍由模型判断。"""
    lines, file, issues = _style_lines(doc), oc._rel(doc), []
    upper = _uppercase_keywords(lines)
    if upper:
        issues.append(_issue('建议', '风格不规范', file,
                             f'逻辑关键字要小写（if / then / else / and / or / not）：{_examples(upper)}', 'low',
                             key='关键字大小写'))
    compare = [line for line in lines if _CONDITION.search(line) and _CN_COMPARE.search(line)]
    if compare:
        issues.append(_issue('建议', '风格不规范', file,
                             f'条件里用符号代替中文比较词（>=、<=、==、!=、>、<）：{_examples(compare)}', 'low',
                             key='中文比较词'))
    depth, where = _nesting_depth(lines)
    if depth > NESTING_LIMIT:
        issues.append(_issue('警告', '风格不规范', file,
                             f'条件嵌套 {depth} 层，超过 {NESTING_LIMIT} 层：「{_snippet(where)}」。'
                             '拆成子操作、改决策表或按优先级扁平化', 'medium', key='嵌套层数'))
    colloquial = [line for line in lines if _COLLOQUIAL.search(line)]
    if colloquial:
        words = sorted({word for line in colloquial for word in _COLLOQUIAL.findall(line)})
        issues.append(_issue('建议', '风格不规范', file,
                             f'逻辑描述里有口语词（{"、".join(words)}）：{_examples(colloquial)}。'
                             '写成明确的条件或数值；不影响理解的可以不改', 'low', key='口语词'))
    return issues


# ---- 跨文档：对象生命周期 ----


def _operation_object_use(docs: dict) -> tuple[dict, dict]:
    """(对象 → 输出它的操作, 对象 → 读它的条目)。读：操作的输入、支撑对象与逻辑描述里的链接，规则、指标里的链接。"""
    produced: dict[str, set] = defaultdict(set)
    read: dict[str, set] = defaultdict(set)
    for stem, doc in docs.items():
        if doc.doc_type == 'operation':
            outputs = _relation_line(doc, '输出') + '\n' + doc.sections.get('输出', '')
            for target in _linked_objects(outputs, docs):
                produced[target].add(stem)
            reads = '\n'.join((_relation_line(doc, '输入'), _relation_line(doc, '支撑'),
                               doc.sections.get('输入', ''), _logic(doc)))
            for target in _linked_objects(reads, docs):
                read[target].add(stem)
        elif doc.doc_type in ('rule', 'metric'):
            for target in _linked_objects(doc.raw, docs):
                read[target].add(stem)
    return produced, read


def _lifecycle_scope(docs: dict, scope: set | None) -> set[str]:
    objects = _objects(docs)
    if scope is None:
        return set(objects)
    chosen = {stem for stem in scope if stem in objects}
    for stem in scope:
        doc = docs.get(stem)
        if doc is not None and doc.doc_type == 'operation':
            chosen |= set(_linked_objects(doc.raw, docs))
    return chosen


def check_lifecycle(docs: dict, scope: set | None) -> list[dict]:
    """没有数据表、也没有操作输出的对象：有人用或有状态属性时报；有操作输出却没人用的对象给建议。"""
    produced, read = _operation_object_use(docs)
    issues = []
    for stem in sorted(_lifecycle_scope(docs, scope)):
        doc, file = docs[stem], oc._rel(docs[stem])
        creators, readers = produced.get(stem, set()), read.get(stem, set())
        if not creators and not _table_backed(doc):
            states = [row.get('中文名称', '').strip() for row in doc.attribute_rows
                      if _STATE_NAME.search(row.get('中文名称', ''))]
            if states:
                issues.append(_issue('警告', '生命周期缺陷', file,
                                     f'对象有状态属性（{"、".join(states)}），但没有数据表，也没有操作输出它，'
                                     '看不出状态由谁改', 'medium', '所有操作的「输出数据的对象」与「输出」里都没有它',
                                     key='状态无人改'))
            elif readers:
                users = '、'.join(f'[[{name}]]' for name in sorted(readers)[:EXAMPLE_LIMIT])
                issues.append(_issue('警告', '生命周期缺陷', file,
                                     f'{users} 用到这个对象，但它没有数据表，也没有操作输出它', 'medium',
                                     '所有操作的「输出数据的对象」与「输出」里都没有它', key='没有来源'))
        elif creators and not readers - creators:
            makers = '、'.join(f'[[{name}]]' for name in sorted(creators)[:EXAMPLE_LIMIT])
            issues.append(_issue('建议', '生命周期缺陷', file,
                                 f'{makers} 输出这个对象，但没有别的操作、规则、指标用到它', 'low', key='没人用'))
    return issues


# ---- 跨文档：同名属性口径 ----


def _enum_values(rule: str) -> frozenset | None:
    match = _ENUM.search(rule)
    if not match:
        return None
    return frozenset(_norm(item) for item in re.split(r'[/／、|]', match.group(1)) if _norm(item))


def _unit(rule: str) -> str | None:
    match = _UNIT.search(rule)
    return _norm(match.group(1)) if match else None


def _formula(rule: str) -> str:
    match = _FORMULA.search(rule)
    if match:
        return match.group(1).strip()
    for segment in re.split(r'[；;]', rule):
        if segment.strip().startswith(_NOT_FORMULA_PREFIX):
            continue
        assigned = _ASSIGNMENT.match(segment)
        if assigned:
            return assigned.group(1).strip()
    return ''


def _caliber_differences(rows: dict) -> list[str]:
    """同名属性（对象 → 属性行）在取值、单位、公式上的不同；一处写了、另一处没写也算。"""
    rules = {stem: row.get('属性规则', '') for stem, row in rows.items()}
    kinds = []
    enums = {stem: _enum_values(rule) for stem, rule in rules.items()}
    if any(enums.values()) and len(set(enums.values())) > 1:
        kinds.append('取值不一致')
    units = {stem: _unit(rule) for stem, rule in rules.items()}
    if any(units.values()) and len(set(units.values())) > 1:
        kinds.append('单位不一致')
    formulas = {_norm(_clean_cell(formula)) for formula in map(_formula, rules.values()) if formula}
    if len(formulas) > 1:
        kinds.append('公式不一致')
    return kinds


def _caliber_confidence(rows: dict) -> str:
    """几处都写了口径却写得不同是 high；有的写了有的没写，可能本来就不是同一个意思，是 medium。"""
    rules = [row.get('属性规则', '') for row in rows.values()]
    every = all(_enum_values(rule) or _unit(rule) or _formula(rule) for rule in rules)
    return 'high' if every else 'medium'


def _is_identifier(row: dict) -> bool:
    """主键、对象引用、编号类属性：取值是各表自己的实例，口径看被引用的那一端，不比。"""
    name = row.get('中文名称', '').strip()
    return (row.get('主键', '').strip() == '是' or row.get('类型', '').strip() == '对象引用'
            or bool(mm.parse_links(row.get('属性规则', ''))) or bool(_IDENTIFIER_NAME.search(name)))


def check_caliber(docs: dict, scope: set | None) -> list[dict]:
    """中文名称完全相同的属性，在不同对象里的「取值：」「单位：」「公式」要一致；只指出不同，不判哪个对。"""
    groups: dict[str, dict] = defaultdict(dict)
    for stem, doc in sorted(_objects(docs).items()):
        for row in doc.attribute_rows:
            name = unicodedata.normalize('NFC', row.get('中文名称', '').strip())
            if _filled(name) and not _is_identifier(row) and stem not in groups[name]:
                groups[name][stem] = row
    issues = []
    for name, rows in sorted(groups.items()):
        if len(rows) < 2 or (scope is not None and not scope & set(rows)):
            continue
        kinds = _caliber_differences(rows)
        if not kinds:
            continue
        files = ', '.join(oc._rel(docs[stem]) for stem in rows)
        detail = '；'.join(f'[[{stem}]] {row.get("属性规则", "").strip() or "（属性规则没写）"}'
                          for stem, row in rows.items())
        issues.append(_issue('警告', '语义口径不一致', files,
                             f'同名属性「{name}」{"、".join(kinds)}：{detail}。需业务确认后统一口径；'
                             '几处本来就不是同一个意思时，改其中一处的中文名称', _caliber_confidence(rows),
                             key=f'{name}|{"、".join(kinds)}'))
    return issues


# ---- 跨文档：派生公式的变量 ----


def _formula_tokens(formula: str) -> list[str]:
    tokens = []
    for raw in _FORMULA_SPLIT.split(_FUNCTION_CALL.sub(' ', formula)):
        token = raw.strip('[]「」"“”`')
        if len(token) < 2 or re.fullmatch(r'[\d.]+', token) or token.lower() in _FUNCTIONS:
            continue
        tokens.append(token)
    return tokens


def _writer_names(rule: str, docs: dict, index: dict) -> set[str]:
    """属性规则里链接的操作（派生：由 [[操作]] 写入）能提供的名称：它的输入输出参数、它关联的对象的属性。"""
    names: set[str] = set()
    for link in mm.parse_links(rule):
        stem = mm.resolve(link, docs)
        if not stem or docs[stem].doc_type != 'operation':
            continue
        operation = docs[stem]
        for row in _params([*operation.input_rows, *operation.output_rows]):
            names |= _param_variants(row, index)
        for target in _linked_objects(operation.sections.get('与object的关联', ''), docs):
            names |= _object_names(docs[target])
    return names


def _expression(formula: str) -> str:
    """只核对写成算式的公式：去掉全角括注后，只剩名称、数字、运算符和半角括号，且至少有一个运算符；写成句子的公式不查。"""
    text = _FULLWIDTH_NOTE.sub(' ', formula).strip()
    bare = _FIELD_ACCESS.sub('x', mm._LINK_RE.sub('x', text))
    return text if _EXPRESSION.match(bare) and _ARITHMETIC.search(bare) else ''


def _unknown_variables(formula: str, known: set[str], docs: dict) -> list[str]:
    formula = _expression(formula)
    if not formula:
        return []
    known = set(known)
    for stem in _linked_objects(formula, docs):
        known |= _object_names(docs[stem])
    unknown = []
    for match in _FIELD_ACCESS.finditer(formula):
        target = mm.resolve(match.group(1), docs)
        if target is None or _norm(match.group(2)) not in _object_names(docs[target]):
            unknown.append(match.group(2))
    bare = _FIELD_ACCESS.sub(' ', mm._LINK_RE.sub(' ', formula))
    unknown += [token for token in _formula_tokens(bare) if _norm(token) not in known]
    return list(dict.fromkeys(unknown))


def check_formula_variables(docs: dict, scope: set | None) -> list[dict]:
    """属性规则里公式的变量，在本对象、公式链接的对象、写入它的操作（参数与关联对象）里都找不到。"""
    index, issues = _attribute_index(docs), []
    for stem, doc in sorted(_objects(docs).items()):
        if scope is not None and stem not in scope:
            continue
        own = _object_names(doc)
        for row in doc.attribute_rows:
            rule = row.get('属性规则', '')
            formula = _formula(rule)
            unknown = _unknown_variables(formula, own | _writer_names(rule, docs, index), docs) if formula else []
            if unknown:
                name = row.get('中文名称', '').strip() or row.get('英文名称', '').strip()
                issues.append(_issue('建议', '派生属性未声明', oc._rel(doc),
                                     f'属性「{name}」的公式里「{"」「".join(unknown)}」在本对象、公式链接的对象和'
                                     '写入它的操作里都找不到', 'medium', f'公式：{formula}', key=f'{name}|{formula}'))
    return issues


# ---- 候选：参数 ----


def parameter_candidate_lists(docs: dict, scope: set | None) -> dict:
    index = _attribute_index(docs)
    lists: dict[str, list] = {INPUT_CHECK: [], OUTPUT_CHECK: []}
    for doc in _in_scope_operations(docs, scope):
        for check, names in parameter_candidates(doc, docs, index).items():
            lists.setdefault(check, []).append({'file': oc._rel(doc), 'names': names})
    return lists


# ---- 候选：关联对象数据支撑 ----


def _primary_names(doc) -> set[str]:
    names: set[str] = set()
    for row in doc.attribute_rows:
        if row.get('主键', '').strip() == '是':
            names |= {_norm(row.get('中文名称', '')), _norm(row.get('英文名称', ''))}
    return {name for name in names if _filled(name)}


def _declared_join(source_doc, target_doc, note: str) -> bool:
    if not note:
        return False
    left, right, error = oc._parse_join_note(note, oc._field_keys(source_doc), oc._field_keys(target_doc))
    return bool(left and right and not error)


def _support(source_doc, target_doc, note: str, objects: dict, by_lower: dict) -> str:
    """有数据支撑时返回依据；没有返回空。两端都绑了数据表的关系交给规则检查（关联字段），也返回依据。"""
    tables = (oc._source_declaration(source_doc, by_lower)[1], oc._source_declaration(target_doc, by_lower)[1])
    if all(tables):
        return '两端都绑了数据表'
    if _declared_join(source_doc, target_doc, note):
        return '声明了关联字段'
    source_keys, target_keys = _primary_names(source_doc), _primary_names(target_doc)
    if source_keys & _object_names(target_doc) or target_keys & _object_names(source_doc):
        return '一端有另一端的主键'
    for stem, doc in objects.items():
        if doc in (source_doc, target_doc):
            continue
        names = _object_names(doc)
        if source_keys & names and target_keys & names:
            return f'[[{stem}]] 同时引用两端'
    return ''


def _relation_reason(source_doc, target_doc, by_lower: dict) -> str:
    missing = [f'[[{doc.path.stem}]]' for doc in (source_doc, target_doc)
               if not oc._source_declaration(doc, by_lower)[1]]
    no_key = [f'[[{doc.path.stem}]]' for doc in (source_doc, target_doc) if not _primary_names(doc)]
    parts = [f'{"、".join(missing)} 没有数据表'] if missing else []
    parts += [f'{"、".join(no_key)} 没标主键'] if no_key else []
    parts.append('没有声明关联字段、一端没有另一端的主键、也没有同时引用两端的对象')
    return '；'.join(parts)


def _relation_notes(objects: dict, docs: dict) -> dict:
    """（源, 关系名, 目标）→ 各处写的括注：同一关系两端各写一次时，有一端声明了关联字段就算声明了。"""
    notes: dict[tuple, list] = defaultdict(list)
    for doc in objects.values():
        for _, source, name, target, note in oc._object_relations(doc, docs):
            notes[(source, name, target)].append(note)
    return notes


def relation_candidates(docs: dict, tables: dict, scope: set | None) -> list[dict]:
    objects, by_lower = _objects(docs), {name.lower(): name for name in tables}
    notes, seen, found = _relation_notes(objects, docs), set(), []
    for stem, doc in sorted(objects.items()):
        if scope is not None and stem not in scope:
            continue
        for _, source, name, target, _note in oc._object_relations(doc, docs):
            key = (source, name, target)
            if key in seen or source not in objects or target not in objects:
                continue
            seen.add(key)
            if any(_support(objects[source], objects[target], note, objects, by_lower) for note in notes[key]):
                continue
            found.append({'file': oc._rel(doc), 'relation': f'{source} -{name}→ {target}',
                          'reason': _relation_reason(objects[source], objects[target], by_lower)})
    return found


# ---- 候选：字段引用 ----


def _known_terms(docs: dict) -> set[str]:
    """引号里出现也不用再判的词：所有属性名、属性取值、条目名与对象别名。"""
    terms = {_norm(stem) for stem in docs}
    for doc in _objects(docs).values():
        terms |= _object_names(doc) | _object_aliases(doc)
        for row in doc.attribute_rows:
            terms |= set(_enum_values(row.get('属性规则', '')) or ())
    return terms


def _quoted_terms(line: str) -> list[str]:
    return [next(group for group in match.groups() if group is not None).strip() for match in _QUOTED.finditer(line)]


def _maybe_field(term: str, known: set[str]) -> bool:
    """引号里的词可能是没对上的字段名：不是已知名称或取值，也不是数字、路径、表达式、带空格的句子。"""
    normalized = _norm(term)
    if not normalized or normalized in known:
        return False
    return not _NUMBER_LIKE.fullmatch(normalized) and not _NOT_A_FIELD.search(term.strip())


def _field_candidates_in(doc, docs: dict, known: set[str]) -> list[dict]:
    own = {_norm(_clean_cell(row.get('参数名称', ''))) for row in (*doc.input_rows, *doc.output_rows)}
    found = []
    for line in _FENCE.sub(' ', _logic(doc)).splitlines():
        linked = _linked_objects(line, docs)
        if not linked:
            continue
        found += [{'file': oc._rel(doc), 'term': term, 'objects': linked, 'line': _snippet(line)}
                  for term in _quoted_terms(line) if _maybe_field(term, known | own)]
    return found


def field_candidates(docs: dict, scope: set | None) -> list[dict]:
    known, found = _known_terms(docs), []
    for stem, doc in sorted(docs.items()):
        if doc.doc_type == 'operation' and (scope is None or stem in scope):
            found += _field_candidates_in(doc, docs, known)
    return found


# ---- 汇总 ----


def _in_scope_operations(docs: dict, scope: set | None) -> list:
    return [doc for stem, doc in sorted(docs.items())
            if doc.doc_type == 'operation' and (scope is None or stem in scope)]


def collect_issues(docs: dict, scope: set | None) -> list[dict]:
    issues = []
    for doc in _in_scope_operations(docs, scope):
        issues += check_output_objects(doc, docs)
        issues += check_style(doc)
    issues += check_lifecycle(docs, scope)
    issues += check_caliber(docs, scope)
    issues += check_formula_variables(docs, scope)
    return issues


def _git(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    executable = shutil.which('git')
    if executable is None:
        raise si.UsageError('找不到 git，只查改动模式比对不了改动前的版本')
    # 固定的 git 参数列表，不经 shell
    return subprocess.run([executable, *args], capture_output=True, timeout=timeout, check=False)  # NOSONAR(S4721)


def _unpack_documents(archive: bytes, root: Path) -> None:
    """只写出包里的普通文件，路径必须落在 root 下（git archive 导出的不压缩包，不用 extractall）。"""
    base = root.resolve()
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:  # NOSONAR(S5042) 逐个成员核对路径后写出
        for member in bundle.getmembers():
            target = (root / member.name).resolve()
            source = bundle.extractfile(member) if member.isfile() else None
            if source is None or not target.is_relative_to(base):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read())


def _base_issues(base: str, scope: set | None) -> set[str]:
    """改动前那一版查出的问题（稳定标识）：只查改动模式据此只记改动带来的问题。"""
    if not _REVISION.match(base) or base.startswith('-'):
        raise si.UsageError(f'改动前的版本写法不对：{base}')
    if _git('rev-parse', '--verify', '--quiet', f'{base}^{{commit}}').returncode != 0:
        raise si.UsageError(f'找不到改动前的版本 {base}：按普通增量模式校验，不带 --base')
    if not _git('ls-tree', '--name-only', base, '--', 'ontology').stdout.strip():
        return set()
    archive = _git('archive', '--format=tar', base, '--', 'ontology', timeout=120)
    if archive.returncode != 0:
        raise si.UsageError(f'导出改动前的版本失败：{archive.stderr.decode(errors="replace").strip()}')
    with tempfile.TemporaryDirectory() as tmp:
        _unpack_documents(archive.stdout, Path(tmp))
        docs = oc.load_ontology(Path(tmp) / 'ontology')
        return {item[KEY] for item in collect_issues(docs, scope)}


def scan(run_dir: Path, ontology_dir: Path, files: list[str] | None, base: str | None) -> str:
    mode = si._mode(run_dir)
    if mode == 'regression':
        raise si.UsageError('回归模式不跑脚本检查：回归只确认刚修的问题')
    if mode == 'change' and not base:
        raise si.UsageError('只查改动模式要带 --base（改动前的版本）')
    docs = oc.load_ontology(ontology_dir)
    scope = {name for name in files if name in docs} if files else None
    issues = collect_issues(docs, scope)
    if mode == 'change':
        before = _base_issues(base, scope)
        issues = [{**item, 'origin': 'change'} for item in issues if item[KEY] not in before]
    issues = [{name: value for name, value in item.items() if name != KEY} for item in issues]
    candidates = {**parameter_candidate_lists(docs, scope),
                  RELATION_CHECK: relation_candidates(docs, oc.load_table_headers(ontology_dir), scope),
                  FIELD_CHECK: field_candidates(docs, scope)}
    (run_dir / CANDIDATES_FILE).write_text(json.dumps(candidates, ensure_ascii=False, indent=1), encoding='utf-8')
    recorded = si.add(run_dir, si.SCRIPT_PART, None, json.dumps(issues, ensure_ascii=False)) if issues else '没有问题'
    si.mark_done(run_dir, si.SCRIPT_PART, None)
    counts = '、'.join(f'{check} {len(items)} 条' for check, items in candidates.items())
    return f'脚本检查：{recorded}；交给模型判断的候选：{counts}'


def _relation_lines(items: list[dict]) -> list[str]:
    return [f'{index}. {item["file"]}：{item["relation"]}（{item["reason"]}）' for index, item in enumerate(items, 1)]


def _field_lines(items: list[dict]) -> list[str]:
    return [f'{index}. {item["file"]}：「{item["term"]}」，同一行的对象 '
            f'{"、".join(f"[[{stem}]]" for stem in item["objects"])}；原文 {item["line"]}'
            for index, item in enumerate(items, 1)]


def _parameter_lines(items: list[dict]) -> list[str]:
    return [f'{index}. {item["file"]}：「{"」「".join(item["names"])}」' for index, item in enumerate(items, 1)]


_HEADS = {
    INPUT_CHECK: '{check}：{count} 个操作有候选（「输入」表的参数，名称、别名、对应列名都没在逻辑描述里出现）',
    OUTPUT_CHECK: '{check}：{count} 个操作有候选（「输出」表的参数，没在逻辑描述里出现，也不是调用的子操作的输出）',
    RELATION_CHECK: '{check}：候选 {count} 条（其余关系已有数据支撑，两端都绑了数据表的由规则检查判断）',
    FIELD_CHECK: '{check}：候选 {count} 条（其余引号里的词能对上属性、取值或条目名）',
}
_LINES = {INPUT_CHECK: _parameter_lines, OUTPUT_CHECK: _parameter_lines,
          RELATION_CHECK: _relation_lines, FIELD_CHECK: _field_lines}


def show_candidates(run_dir: Path, check: str) -> str:
    if check not in CANDIDATE_CHECKS:
        raise si.UsageError(f'检查项「{check}」没有候选清单，应为 {" / ".join(CANDIDATE_CHECKS)}')
    path = run_dir / CANDIDATES_FILE
    try:
        items = json.loads(path.read_text(encoding='utf-8')).get(check, [])
    except (OSError, ValueError, AttributeError):
        return f'{check}：没有候选清单（脚本检查没跑成），按本项原文逐条判断'
    if not items:
        return f'{check}：没有要判断的候选'
    head = _HEADS[check].format(check=check, count=len(items))
    lines = _LINES[check](items[:CANDIDATE_LIMIT])
    tail = [f'……另有 {len(items) - CANDIDATE_LIMIT} 条没列出，先判断以上的'] if len(items) > CANDIDATE_LIMIT else []
    return '\n'.join([head, *lines, *tail])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='语义检查里按写法能判定的部分')
    commands = parser.add_subparsers(dest='command', required=True)
    scan_parser = commands.add_parser('scan', help='查一遍，问题记进问题目录')
    scan_parser.add_argument('--dir', required=True)
    scan_parser.add_argument('--ontology', default='ontology')
    scan_parser.add_argument('--files', nargs='*', default=None)
    scan_parser.add_argument('--base', default=None)
    candidates_parser = commands.add_parser('candidates', help='打印给模型判断的候选')
    candidates_parser.add_argument('--dir', required=True)
    candidates_parser.add_argument('--check', required=True)
    return parser


def main(argv: list | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        run_dir = si._run_dir(args.dir)
        if args.command == 'scan':
            _emit(scan(run_dir, Path(args.ontology), args.files, args.base))
        else:
            _emit(show_candidates(run_dir, args.check.strip()))
    except si.UsageError as error:
        _emit(str(error))
        return 2
    except (OSError, subprocess.SubprocessError) as error:
        _emit(f'脚本检查失败：{error}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
