#!/usr/bin/env python3
"""Ontology Checker — validates business knowledge ontology documents."""

import argparse
import ast
import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Optional
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPORT_TZ = ZoneInfo("Asia/Shanghai")

# Sibling script under .claude/scripts/; works when invoked as
# `python3 .claude/scripts/ontology_checker.py` (sys.path[0] is the script dir).
sys.path.append(str(Path(__file__).resolve().parent))
from knowledge_helper import parse_frontmatter as _hk_parse_frontmatter
from script_contract import ScriptContractError, parse_script_contract, script_bound_operation
from script_descriptor import descriptor_issues
from operation_relations import (
    called_operation_stems as _called_operation_stems,
    caller_operation_stems as _caller_operation_stems,
    entry_operations,
    link_stems as _stems_in_section,
    output_objects,
    parse_relation,
    standalone_flag,
    stops_before_call,
    sub_operation_call_sites as _extract_sub_operation_refs,
)
from table_profile import missing_text_versions as _missing_text_versions, table_headers as _read_table_headers, \
    table_profiles as _read_table_profiles
import field_semantics
import industry_rules
import onto_metamodel as mm
import schema_reconcile

# =============================================================================
# DATA MODELS
# =============================================================================

@dataclass
class OntologyDoc:
    path: Path
    doc_type: str          # "object" | "operation" | "action"
    raw: str
    sections: dict = field(default_factory=dict)
    wiki_links: list = field(default_factory=list)
    attribute_rows: list = field(default_factory=list)   # object docs
    input_rows: list = field(default_factory=list)       # operation docs
    output_rows: list = field(default_factory=list)      # operation docs
    action_rows: list = field(default_factory=list)      # operation docs (empty when action phase disabled)

@dataclass
class Issue:
    file: str
    severity: str   # "错误" | "警告" | "建议"
    category: str
    message: str
    source: str     # "规则检查" | "LLM语义"


# =============================================================================
# PARSER
# =============================================================================

def extract_sections(raw: str) -> dict:
    """Extract heading sections. Keys have trailing colons stripped."""
    sections = {}
    current = None
    buffer = []
    for line in raw.split('\n'):
        m = re.match(r'^#{1,3}\s+(.+)', line)
        if m:
            if current is not None:
                sections[current] = '\n'.join(buffer).strip()
            current = m.group(1).strip().rstrip('：:').strip()
            buffer = []
        else:
            if current is not None:
                buffer.append(line)
    if current is not None:
        sections[current] = '\n'.join(buffer).strip()
    return sections


def extract_wiki_links(raw: str) -> list:
    """[[链接]] 的全名（去掉路径前缀、别名与扩展名，保留 `#锚点`），按元模型解析。

    比对条目时用 `_resolve_link`：先按全名、再按去掉锚点的名称找文件（onto_metamodel.resolve）。
    """
    links = []
    for link in mm.parse_links(raw):
        if link.name and link.full_name not in links:
            links.append(link.full_name)
    return links


def _resolve_link(link: str, all_docs) -> Optional[str]:
    """链接全名 → 已有条目名；指不到时 None（`#` 是锚点，存量文件名带 `#` 的按全名先匹配）。"""
    return mm.resolve(link, all_docs)


def parse_markdown_table(text: str) -> list:
    """Parse a markdown table into list of dicts. Returns [] if no valid table."""
    lines = [l for l in text.split('\n') if re.match(r'^\s*\|', l)]
    if len(lines) < 3:
        return []
    headers = [h.strip() for h in lines[0].split('|')[1:-1]]
    if not re.match(r'^\s*\|[\s\-:|]+\|', lines[1]):
        return []
    rows = []
    for line in lines[2:]:
        cells = [c.strip() for c in line.split('|')[1:-1]]
        if len(cells) >= len(headers):
            rows.append({headers[i]: cells[i] for i in range(len(headers))})
    return rows


def load_ontology(ontology_dir: Path) -> dict:
    """Load all object, operation, and action docs. Returns {stem: OntologyDoc}.

    Cross-category stem duplicates are silently overwritten here; they are surfaced
    as Issues via ``check_duplicate_stems`` during rule checks.
    """
    docs = {}
    if ontology_dir.is_symlink():  # 符号链接（目录或文件）不读：链接可以指到工作区外
        return docs
    # ontology/logic 是旧版目录，兼容读取为 operation（范式升级 ADR-0004）
    for subdir, dtype in [('object', 'object'), ('operation', 'operation'), ('logic', 'operation'), ('rule', 'rule'), ('metric', 'metric'), ('action', 'action')]:
        d = ontology_dir / subdir
        if d.exists() and not d.is_symlink():
            files = d.rglob('*.md') if subdir in ('object', 'operation', 'logic') else d.glob('*.md')
            for f in sorted(files):
                if f.name.lower() == 'index.md':
                    continue  # 目录索引不是实体文档
                if f.is_symlink() or not f.is_file():
                    continue
                docs[f.stem] = load_doc(f, dtype)
    return docs


# 资料分析报告的业务项分类。提取阶段按它分流（操作→ontology/operation、
# 规则→ontology/rule、指标→ontology/metric），这里反过来用它查文档有没有落错
# 目录。报告格式与报告侧的检查见 `.claude/scripts/research_checker.py`。
REPORT_INVENTORY_SECTION = '业务项清单'
REPORT_CATEGORY_TYPES = {'对象': 'object', '操作': 'operation', '规则': 'rule', '指标': 'metric'}


def load_report_categories(ontology_dir: Path) -> dict:
    """{业务项名称: doc_type}；没有报告或没有分类列时为空，放错目录的检查随之跳过。

    同一名称在多份报告里分类不一致时整条丢弃——互相矛盾的依据不足以判错。
    """
    research_dir = ontology_dir.resolve().parent / 'research'
    if not research_dir.is_dir():
        return {}
    seen = {}
    for path in sorted(research_dir.glob('*.md')):
        if path.name.lower() == 'index.md':
            continue
        try:
            raw = path.read_text(encoding='utf-8')
        except OSError:
            continue
        section = extract_sections(raw).get(REPORT_INVENTORY_SECTION, '')
        for row in parse_markdown_table(section):
            name = (row.get('业务项名称') or '').strip()
            doc_type = REPORT_CATEGORY_TYPES.get((row.get('分类') or '').strip())
            if not name or doc_type is None:
                continue
            seen.setdefault(name, set()).add(doc_type)
    return {name: types.pop() for name, types in seen.items() if len(types) == 1}


KNOWLEDGE_REQUIRED_FIELDS = (
    'name', 'type', 'slug', 'scopes', 'source', 'confidence', 'revisions', 'related'
)
KNOWLEDGE_VALID_TYPES = ('correction', 'convention', 'terminology', 'domain-rule')
KNOWLEDGE_VALID_CONFIDENCE = ('high', 'medium', 'low')


def check_knowledge(ontology_dir):
    knowledge_dir = ontology_dir / 'knowledge'
    if not knowledge_dir.exists():
        return []
    issues = []

    seen_files = set()
    for f in sorted(knowledge_dir.glob('*.md')):
        if f.name == 'INDEX.md':
            continue
        seen_files.add(f.name)
        rel = f'knowledge/{f.name}'
        raw = f.read_text(encoding='utf-8')
        try:
            fm, _ = _hk_parse_frontmatter(raw)
        except ValueError:
            issues.append(Issue(file=rel, severity='错误', category='知识结构',
                                message='缺少或无法解析 frontmatter',
                                source='规则检查'))
            continue
        for field_ in KNOWLEDGE_REQUIRED_FIELDS:
            if field_ not in fm:
                issues.append(Issue(file=rel, severity='错误', category='知识字段',
                                    message=f'frontmatter 缺少必需字段：{field_}',
                                    source='规则检查'))
        if fm.get('type') and fm['type'] not in KNOWLEDGE_VALID_TYPES:
            issues.append(Issue(file=rel, severity='错误', category='知识类型',
                                message=f'非法类型：{fm["type"]}',
                                source='规则检查'))
        if fm.get('confidence') and fm['confidence'] not in KNOWLEDGE_VALID_CONFIDENCE:
            issues.append(Issue(file=rel, severity='错误', category='知识置信度',
                                message=f'非法置信度：{fm["confidence"]}',
                                source='规则检查'))
        # filename = {type}-{slug}.md
        expected = f'{fm.get("type", "")}-{fm.get("slug", "")}.md'
        if expected != f.name:
            issues.append(Issue(file=rel, severity='错误', category='知识文件名',
                                message=f'文件名应为 {expected}，实际 {f.name}',
                                source='规则检查'))

    index_path = knowledge_dir / 'INDEX.md'
    if index_path.exists():
        index_text = index_path.read_text(encoding='utf-8')
        for fname in seen_files:
            if fname not in index_text:
                issues.append(Issue(file='knowledge/INDEX.md', severity='警告',
                                    category='知识索引',
                                    message=f'INDEX.md 未收录 {fname}，请运行 knowledge_helper.py sync-index',
                                    source='规则检查'))

    return issues


# CLAUDE.md 规则 3：ontology/ 下允许放 .md 文件的子目录白名单。
# diagrams/ 仅放 .drawio，不在 .md 白名单内；scripts/ 下只允许与 .py 同名的脚本描述符
# （script_descriptor.py 生成，--include-scripts 校验它与 .py 是否同步），见 check_file_locations。
ALLOWED_MD_SUBDIRS = (
    'object', 'operation', 'logic', 'rule', 'metric', 'action', 'data-mock',
    'diagrams-summary', 'testcase', 'knowledge',
)
SCRIPT_DESCRIPTOR_SUBDIR = 'scripts'

# 知识包导出范围（与 backend export_package_zip 一致）：只有这些目录的内容
# 会送达 consumer。logic 为 operation 的旧目录兼容（ADR-0004），不再推荐新建。
PACKAGED_SUBDIRS = ('object', 'operation', 'logic', 'rule', 'metric')
RECOMMENDED_PACKAGED_SUBDIRS = ('object', 'operation', 'rule', 'metric')

# 按设计就不该进知识包的过程产物目录——不提示。
WORKING_ARTIFACT_SUBDIRS = ('data-mock', 'diagrams-summary', 'testcase')

# 求解契约受管目录：只由后端接口写入（守卫拒绝直接写），检查器只读取、提示断链。
SOLVER_SUBDIR = 'solver'


def check_file_locations(ontology_dir: Path) -> list:
    """CLAUDE.md 规则 3：ontology/ 下的 .md 文件必须放在白名单子目录中。"""
    if not ontology_dir.exists():
        return []
    issues = []
    allowed_str = '、'.join(ALLOWED_MD_SUBDIRS)
    for f in sorted(ontology_dir.rglob('*.md')):
        rel = f.relative_to(ontology_dir)
        parts = rel.parts
        # 跳过隐藏目录里的文件（避免 .git/ 等的潜在干扰）
        if any(p.startswith('.') for p in parts[:-1]):
            continue
        # index.md 是平台维护的目录索引，允许出现在任意子目录
        if f.name.lower() == 'index.md':
            continue
        if len(parts) == 2 and parts[0] == SCRIPT_DESCRIPTOR_SUBDIR and f.with_suffix('.py').is_file():
            continue  # 脚本描述符
        if len(parts) == 1:
            issues.append(Issue(
                file=str(rel), severity='错误', category='文件位置',
                message=f'ontology/ 根目录不允许直接放 .md 文件；请移至白名单子目录之一：{allowed_str}',
                source='规则检查',
            ))
        elif parts[0] == SOLVER_SUBDIR:
            issues.append(Issue(
                file=str(rel), severity='错误', category='文件位置',
                message=f'ontology/solver/ 是平台受管的求解契约目录，不放知识文档；允许的子目录：{allowed_str}',
                source='规则检查',
            ))
        elif parts[0] not in ALLOWED_MD_SUBDIRS:
            issues.append(Issue(
                file=str(rel), severity='错误', category='文件位置',
                message=f'文件位于 ontology/{parts[0]}/ —— 非白名单目录；允许的子目录：{allowed_str}',
                source='规则检查',
            ))
    return issues


def check_unpackaged_knowledge(ontology_dir: Path) -> list:
    """白名单内但不进知识包的目录里存在知识文档 —— consumer 永远看不到。

    这类内容本身合法（建模代理的上下文沉淀），但常被误当作"补知识"的落点，
    导致改了不生效。此处只提示，不判错。
    """
    if not ontology_dir.exists():
        return []
    silent = set(PACKAGED_SUBDIRS) | set(WORKING_ARTIFACT_SUBDIRS)
    packaged_str = '、'.join(RECOMMENDED_PACKAGED_SUBDIRS)
    issues = []
    for subdir in ALLOWED_MD_SUBDIRS:
        if subdir in silent:
            continue
        d = ontology_dir / subdir
        if not d.is_dir():
            continue
        docs = [f for f in sorted(d.rglob('*.md')) if f.name.lower() != 'index.md']
        if not docs:
            continue
        issues.append(Issue(
            file=f'{subdir}/', severity='警告', category='打包范围',
            message=(
                f'ontology/{subdir}/ 有 {len(docs)} 个知识文档，但该目录不进知识包，'
                f'consumer 检索不到；若这些内容需要被问答使用，请建模为 {packaged_str} '
                f'中的条目（案例/方案类知识 → ontology/rule/ 的场景规则）。'
            ),
            source='规则检查',
        ))
    return issues


def _solver_bound_operation(binding: Path) -> str:
    """binding.yaml 顶层 `operation:` 标量；后端用 yaml.safe_dump 写出，逐行即可取到。"""
    for line in binding.read_text(encoding='utf-8').splitlines():
        m = re.match(r'^operation:\s*(.+?)\s*$', line)
        if m:
            return m.group(1).strip('\'"')
    return ''


def check_solver_bindings(ontology_dir: Path) -> list:
    """求解契约绑定的 Operation 被删除或改名后，发布会被求解门禁阻断。

    只提示断链（警告，不阻断提交）：契约由求解模型面板维护，模型不能改
    ontology/solver/，修复方式是恢复 Operation 原名，或请用户在面板里改绑定。
    """
    solver_dir = ontology_dir / SOLVER_SUBDIR
    if not solver_dir.is_dir():
        return []
    stems = set()
    for subdir in ('operation', 'logic'):
        directory = ontology_dir / subdir
        if directory.is_dir():
            stems.update(f.stem for f in directory.glob('*.md'))
    issues = []
    for binding in sorted(solver_dir.glob('*/binding.yaml')):
        operation = _solver_bound_operation(binding)
        if not operation or operation in stems:
            continue
        issues.append(Issue(
            file=str(binding.relative_to(ontology_dir)), severity='警告', category='求解契约',
            message=(f'求解契约「{binding.parent.name}」绑定的 Operation「{operation}」不存在，发布会被求解门禁阻断；'
                     '已绑定求解契约的 Operation 不要删除或改名，确需调整请恢复原名，或提示用户在求解模型面板中修改绑定。'),
            source='规则检查',
        ))
    return issues


def check_duplicate_stems(ontology_dir: Path) -> list:
    """Detect files whose stem collides across object/operation/action — [[links]] become ambiguous."""
    by_stem: dict = {}
    for subdir in ('object', 'operation', 'logic', 'rule', 'metric', 'action'):
        d = ontology_dir / subdir
        if not d.exists():
            continue
        files = d.rglob('*.md') if subdir in ('object', 'operation', 'logic') else d.glob('*.md')
        for f in sorted(files):
            if f.name.lower() == 'index.md':
                continue  # 平台目录索引不是实体，不参与 [[链接]] 语义
            by_stem.setdefault(f.stem, []).append(f)
    issues = []
    for stem, paths in by_stem.items():
        if len(paths) <= 1:
            continue
        others = '、'.join(str(p.relative_to(ontology_dir)) for p in paths[1:])
        issues.append(Issue(
            file=str(paths[0].relative_to(ontology_dir)),
            severity='错误', category='重名',
            message=f'文件名 "{stem}.md" 在多个分类中重复（另见 {others}），[[链接]]会出现歧义',
            source='规则检查',
        ))
    return issues


def check_todo_placeholders(doc: OntologyDoc) -> list:
    """Flag TODO placeholders left in committed ontology docs.

    Canonical format is `TODO: 待补充{字段名}` per VALIDATION_BOUNDARIES.md「TODO 占位符」.
    Any line containing `TODO:` is reported as a 警告 / 未完成项.
    Non-canonical prefixes (e.g., `TODO: 需补充X`) are still caught and message hints
    the canonical form so authors fix the wording.
    """
    issues = []
    rel = _rel(doc)
    for lineno, line in enumerate(doc.raw.splitlines(), start=1):
        m = re.search(r'TODO:\s*(\S[^\n]{0,80})', line)
        if not m:
            continue
        snippet = m.group(0).strip()
        is_canonical = '待补充' in snippet
        hint = '' if is_canonical else '（建议改为 `TODO: 待补充{字段名}` 统一格式）'
        issues.append(Issue(
            file=rel, severity='警告', category='未完成项',
            message=f'第 {lineno} 行残留占位符 `{snippet}`{hint}',
            source='规则检查',
        ))
    return issues


def load_doc(path: Path, doc_type: str) -> OntologyDoc:
    raw = path.read_text(encoding='utf-8')
    sections = extract_sections(raw)
    # 章节名随范式升级迁移（ADR-0004）：旧文档章节读取时归一为新名
    if '与logic的关联' in sections and '与operation的关联' not in sections:
        sections['与operation的关联'] = sections.pop('与logic的关联')
    wiki_links = extract_wiki_links(raw)
    attribute_rows, input_rows, output_rows, action_rows = [], [], [], []
    if doc_type == 'object':
        if '对象属性清单' not in sections and '字段' in sections:
            # 从 Hub 导入的知识包对象文档使用导出后的「# 字段」表（见 line 526）：读取时归一为属性清单口径
            sections['对象属性清单'] = sections['字段']
            raw_rows = parse_markdown_table(sections['字段'])
            col_map = {
                '字段 key': '英文名称', '字段key': '英文名称', '中文名': '中文名称',
                '业务说明': '描述', '必填': '主键', '别名': '属性别名', '属性规则': '规则',
            }
            attribute_rows = [
                {col_map.get(k, k): v for k, v in row.items()}
                for row in raw_rows
            ]
        else:
            attribute_rows = parse_markdown_table(sections.get('对象属性清单', ''))
    elif doc_type == 'operation':
        input_rows = parse_markdown_table(sections.get('输入', ''))
        output_rows = parse_markdown_table(sections.get('输出', ''))
        action_rows = parse_markdown_table(sections.get('与动作(action)的关联', ''))
    return OntologyDoc(
        path=path, doc_type=doc_type, raw=raw, sections=sections,
        wiki_links=wiki_links, attribute_rows=attribute_rows,
        input_rows=input_rows, output_rows=output_rows, action_rows=action_rows,
    )


# =============================================================================
# RULE CHECKER
# =============================================================================

OBJECT_REQUIRED_SECTIONS = ['对象描述', '对象别名', '英文名称', '对象属性清单']
# 数据来源：发布包「来源Sheet」与 object-data-mappings.json 的唯一声明口径，
# 缺它对象就绑不到物理表、数据问答查不到；纯概念对象填"无"即可，故列为建议而非必需
OBJECT_OPTIONAL_SECTIONS = ['数据来源', '关联对象']
OBJECT_REQUIRED_COLUMNS = ['中文名称', '英文名称', '描述', '主键', '类型']

OPERATION_REQUIRED_SECTIONS = ['业务描述', '与operation的关联', '与object的关联', '输入', '输出', '逻辑描述']
OPERATION_INPUT_REQUIRED_COLUMNS = ['参数名称', '描述']
OPERATION_OUTPUT_REQUIRED_COLUMNS = ['参数名称', '描述']
ACTION_REQUIRED_SECTIONS = ['动作描述']

# 范式升级（ADR-0004）：规则/指标为一等实体
RULE_REQUIRED_SECTIONS = ['规则描述', '适用对象', '约束表达']
METRIC_REQUIRED_SECTIONS = ['指标描述', '计算公式', '数据来源']

_FIELD_ALIAS_SEPARATORS = re.compile(r'[,，、;；]')
_EMPTY_FIELD_ALIAS_MARKERS = {'无', '-', '—', '–', 'n/a'}


def _normalize_field_name(value: str) -> str:
    """字段名的比较口径：NFC 归一化并去掉首尾空白，纯 ASCII 名称不区分大小写。"""
    text = unicodedata.normalize('NFC', (value or '').strip())
    return text.lower() if text.isascii() else text


def _field_alias_tokens(value: str) -> list[str]:
    text = (value or '').strip()
    if not text:
        return []
    return [
        token for token in (item.strip() for item in _FIELD_ALIAS_SEPARATORS.split(text))
        if token and unicodedata.normalize('NFKC', token).lower() not in _EMPTY_FIELD_ALIAS_MARKERS
    ]


def check_object_field_name_conflicts(doc: OntologyDoc) -> list:
    """检查对象内 key、中文名、别名是否指向多个不同字段。
    """
    if doc.doc_type != 'object' or not doc.attribute_rows:
        return []
    claims_by_name: dict[str, list[tuple[str, str, str]]] = {}
    for row in _exported_attribute_rows(doc):
        field_key = (row.get('英文名称') or '').strip()
        if not field_key:
            continue
        claims = [('key', field_key, field_key)]
        cn_name = (row.get('中文名称') or '').strip()
        if cn_name:
            claims.append(('中文名', cn_name, field_key))
        claims.extend(('别名', alias, field_key) for alias in _field_alias_tokens(row.get('属性别名', '')))
        for kind, value, owner in claims:
            normalized = _normalize_field_name(value)
            if normalized:
                claims_by_name.setdefault(normalized, []).append((kind, value, owner))

    issues = []
    for claims in claims_by_name.values():
        field_keys = sorted({claim[2] for claim in claims}, key=_normalize_field_name)
        if len(field_keys) <= 1:
            continue
        display = sorted(
            claims,
            key=lambda claim: ({'key': 0, '中文名': 1, '别名': 2}[claim[0]], _normalize_field_name(claim[1])),
        )[0]
        ordered_claims = sorted(
            claims,
            key=lambda claim: (
                _normalize_field_name(claim[2]),
                {'key': 0, '中文名': 1, '别名': 2}[claim[0]],
            ),
        )
        declaration_lines = []
        for kind, value, owner in ordered_claims:
            declaration_lines.append(f'字段“{owner}”的{kind}原值“{value}”')
        declarations = '，'.join(declaration_lines)
        issues.append(Issue(
            file=_rel(doc), severity='错误', category='字段名称冲突',
            message=(f'对象“{doc.path.stem}”的字段名称“{display[1]}”同时用于字段：{"、".join(field_keys)}；'
                     f'原始声明：{declarations}。请根据字段语义将冲突别名改为准确且唯一的名称，禁止删除别名。'),
            source='规则检查',
        ))
    return issues


# 发布时「# 对象属性清单」整段换成「# 字段」表，只留英文名称有值的行（后端 package_mapping 的
# parse_object_doc / rewrite_object_body，空值口径同其 _is_empty）；一行有值的都没有、或没有这一级
# 标题时原表照发。consumer 导入时校验的是发布包里的这张表
_EXPORT_EMPTY_FIELD_KEYS = {'', '无', '-', '—', '–', 'n/a'}
_EXPORT_FIELDS_HEADING = '# 对象属性清单'


def _export_drops_field(row: dict) -> bool:
    key = (row.get('英文名称') or '').strip()
    return key.lower() in _EXPORT_EMPTY_FIELD_KEYS or key.startswith('{')


def _exported_attribute_rows(doc: OntologyDoc) -> list:
    """发布包里该对象字段表的行。"""
    kept = [row for row in doc.attribute_rows if not _export_drops_field(row)]
    rewritten = bool(kept) and any(line.strip() == _EXPORT_FIELDS_HEADING for line in doc.raw.split('\n'))
    return kept if rewritten else doc.attribute_rows


def check_object_field_keys(doc: OntologyDoc) -> list:
    """属性英文名称是知识包的字段 key：发布包里有中文名或别名却没填、或重复时，consumer 导入拒绝整包。

    与 consumer validate_field_aliases 同一口径（重复按 NFC 规范化、ASCII 不区分大小写比较），
    只看发布包里的行：英文名称留空的行有别的行带英文名称时，发布会把它丢掉，不拦，这里也不报。
    """
    if doc.doc_type != 'object' or not doc.attribute_rows:
        return []
    unnamed, keys_by_name = [], {}
    for row in _exported_attribute_rows(doc):
        key = (row.get('英文名称') or '').strip()
        if key:
            keys_by_name.setdefault(_normalize_field_name(key), []).append(key)
            continue
        label = (row.get('中文名称') or '').strip() or '、'.join(_field_alias_tokens(row.get('属性别名', '')))
        if label:
            unnamed.append(label)
    issues = []
    if unnamed:
        shown = '、'.join(unnamed[:5]) + ('…' if len(unnamed) > 5 else '')
        issues.append(Issue(
            file=_rel(doc), severity='错误', category='命名约束',
            message=f'{len(unnamed)} 个属性没填英文名称（{shown}）：英文名称是知识包的字段 key，留空时发布会被拒。'
                    '补上英文名称（从库里读取的用真实列名），用不到的属性整行删掉',
            source='规则检查'))
    for keys in keys_by_name.values():
        if len(keys) < 2:
            continue
        names = ''.join(f'「{key}」' for key in dict.fromkeys(keys))
        issues.append(Issue(
            file=_rel(doc), severity='错误', category='命名约束',
            message=f'属性英文名称{names}出现 {len(keys)} 次（不区分大小写）：英文名称是知识包的字段 key，'
                    '重复时发布会被拒。同一个属性合成一行，不同属性改用各自的英文名称',
            source='规则检查'))
    return issues


def _rel(doc: OntologyDoc) -> str:
    parts = doc.path.parts
    for i, p in enumerate(parts):
        if p in ('object', 'operation', 'logic', 'rule', 'metric', 'action'):
            return '/'.join(parts[i:])
    return doc.path.name


def markdown_headings(raw: str) -> list[tuple[int, str, int]]:
    """ATX 标题及零基行号；代码块里的示例标题不参与来源定位。"""
    result, fence = [], None
    for index, line in enumerate(raw.splitlines()):
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if fence:
            same_fence = marker and marker[1][0] == fence[0]
            if same_fence and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        heading = re.match(r'^ {0,3}(#{1,6})[ \t]+(.+?)\s*$', line)
        if heading:
            title = re.sub(r'[ \t]+#+[ \t]*$', '', heading[2]).strip()
            result.append((len(heading[1]), title, index))
    return result


def check_report_source_anchors(doc: OntologyDoc, root: Path) -> list:
    """核对显式引用的本地资料分析报告小节，不把候选列表里的同名文本当成标题。"""
    pattern = r'`(research/[^`\r\n]+\.md)#([^`\r\n]+)`|\[[^\]\r\n]*\]\((research/[^#\r\n]+\.md)#([^\r\n]+?)\)'
    references = set()
    for match in re.finditer(pattern, doc.raw):
        path, anchor = match.group(1, 2) if match[1] else match.group(3, 4)
        references.add((path, anchor.strip()))
    issues = []
    for rel, anchor in sorted(references):
        path = root / rel
        if not path.resolve().is_relative_to(root.resolve()):
            issues.append(Issue(_rel(doc), '错误', '来源小节失效', '报告来源路径超出当前工作区', '规则检查'))
            continue
        # 发布包和继承项目可以不含 research/；非本地来源由带权限的来源解析器处理。
        if not path.is_file():
            continue
        try:
            titles = [title for _level, title, _line in markdown_headings(path.read_text(encoding='utf-8'))]
        except (OSError, UnicodeError):
            issues.append(Issue(_rel(doc), '错误', '来源小节失效', f'来源报告无法读取：{rel}', '规则检查'))
            continue
        if titles.count(anchor) != 1:
            reason = '不存在' if anchor not in titles else '不唯一'
            issues.append(Issue(_rel(doc), '错误', '来源小节失效',
                                f'来源报告「{rel}」的小节「{anchor}」{reason}；核对实际标题后修正来源，不能用候选摘要代替详细小节',
                                '规则检查'))
    return issues


# --- Rule / Metric checks（通用结构 + 链接存在性）---

def check_entity_structure(doc: OntologyDoc, required_sections: list, cn: str) -> list:
    issues = []
    for section in required_sections:
        if section not in doc.sections or not doc.sections[section].strip():
            issues.append(Issue(
                file=_rel(doc), severity='错误', category='结构缺失',
                message=f'缺少必需章节「{section}」（{cn}模板要求）',
                source='规则检查',
            ))
    return issues


def check_entity_links(doc: OntologyDoc, all_docs: dict, cn: str) -> list:
    issues = []
    known = set(all_docs.keys())
    for link in doc.wiki_links:
        target = mm.parse_link_text(link).name
        if target and _resolve_link(link, known) is None:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='链接失效',
                message=f'{cn}引用了不存在的文档 [[{target}]]',
                source='规则检查',
            ))
    return issues


# 实体类型由所在目录决定（见 load_ontology）：规则/指标留在 operation 目录，
# 发布包会把它们当 operations 打包、studio 图谱也按 operation 建节点，知识包
# 五元组整条链路都跟着错。放错目录因此是错误级。
ENTITY_TARGET_DIRS = {'rule': 'ontology/rule/', 'metric': 'ontology/metric/'}
ENTITY_TYPE_LABELS = {'object': '对象', 'operation': '操作', 'rule': '规则', 'metric': '指标'}
# 提取时常把报告里的「XX规则」落成「XX」。这只能算迹象、不是依据：流程图来源的操作
# 完全可能和某条规则同名、只差这个后缀，所以按后缀对上的只给警告，不拦提交。
ENTITY_NAME_SUFFIXES = {'规则': 'rule', '指标': 'metric'}


def _suffix_inferred_placement(doc: OntologyDoc, report_categories: dict) -> list:
    """报告里没有同名项，却有"同名 + 规则/指标后缀"的项：疑似改名后放错目录。"""
    stem = doc.path.stem
    if stem in report_categories:
        return []  # 报告对这个名字有明确分类，以它为准，不做推断
    for suffix, doc_type in ENTITY_NAME_SUFFIXES.items():
        if report_categories.get(stem + suffix) != doc_type:
            continue
        label = ENTITY_TYPE_LABELS[doc_type]
        return [Issue(
            file=_rel(doc), severity='警告', category='目录归属',
            message=(f'疑似{label}被写成了操作：资料分析报告的业务项清单里有{label}'
                     f'「{stem}{suffix}」，本文档同名但少了后缀。若它就是那条{label}，'
                     f'按 .claude/templates/{doc_type}-template.md 重写后迁到 '
                     f'{ENTITY_TARGET_DIRS[doc_type]}；若是另一个同名操作，忽略本条'),
            source='规则检查',
        )]
    return []


def check_entity_placement(doc: OntologyDoc, report_categories: dict) -> list:
    """规则/指标被写进了 operation 目录。

    判错误只认确定性信号：资料分析报告对这个文件名声明的分类，或文档自身就是
    rule/metric 模板的段落集。名字只是"少了规则/指标后缀"的按警告提示，不拦提交。
    纯按文件名猜的启发式不进这里——命名约束由提取侧的 agent 守住。
    """
    if doc.doc_type != 'operation':
        return []
    declared = report_categories.get(doc.path.stem)
    sections = set(doc.sections)
    if declared in ENTITY_TARGET_DIRS:
        expected = declared
        reason = f'资料分析报告的业务项清单把它的分类写成「{ENTITY_TYPE_LABELS[declared]}」'
    elif set(RULE_REQUIRED_SECTIONS) <= sections:
        expected = 'rule'
        reason = f'文档章节是规则模板（{"、".join(RULE_REQUIRED_SECTIONS)}）'
    elif set(METRIC_REQUIRED_SECTIONS) <= sections:
        expected = 'metric'
        reason = f'文档章节是指标模板（{"、".join(METRIC_REQUIRED_SECTIONS)}）'
    else:
        return _suffix_inferred_placement(doc, report_categories)
    return [Issue(
        file=_rel(doc), severity='错误', category='目录归属',
        message=(f'{reason}，但文件在 ontology/operation/ 下：'
                 f'{ENTITY_TYPE_LABELS[expected]}必须放在 {ENTITY_TARGET_DIRS[expected]}，'
                 f'按 .claude/templates/{expected}-template.md 重写后迁过去'),
        source='规则检查',
    )]


# --- Object checks ---

def check_object_structure(doc: OntologyDoc) -> list:
    issues = [
        Issue(file=_rel(doc), severity='错误', category='结构缺失',
              message=f'缺少必需章节：# {s}', source='规则检查')
        for s in OBJECT_REQUIRED_SECTIONS if s not in doc.sections
    ]
    for s in OBJECT_OPTIONAL_SECTIONS:
        if s not in doc.sections:
            issues.append(Issue(file=_rel(doc), severity='建议', category='结构缺失',
                                message=f'建议添加章节：# {s}', source='规则检查'))
    return issues


# 数据来源首行即表名（与后端 package_mapping 同一口径），写成说明句会绑不上表；
# 表名（Sheet 名）不含句读、反引号和 [[链接]]
_SOURCE_SENTENCE_RE = re.compile(r"[，。；：、`]|\[\[")
_SOURCE_NONE_RE = re.compile(r"无\s*[（(，,。：:；;]")
# 属性规则里带这些标记的属性本来就不在数据表里：operation 计算得到的、取自文档的常量
_NON_STORED_MARKERS = ('派生：', '派生:', '非库字段')


def _source_first_line(doc: OntologyDoc) -> str:
    body = re.sub(r"\{[^{}]*\}", " ", doc.sections.get('数据来源', ''), flags=re.S)
    for line in body.split('\n'):
        first = line.strip().lstrip('-*').strip()
        if first and not first.startswith(('|', '>', '{')):
            return first
    return ''


def _declares_none(first: str) -> bool:
    return first in ('无', '-', '—') or bool(_SOURCE_NONE_RE.match(first))


def _is_bare_name(first: str) -> bool:
    """首行是否只写了表名：整行一个 `表名`，或不含句读、反引号、[[链接]]。"""
    return bool(re.fullmatch(r"`[^`]+`", first)) or not _SOURCE_SENTENCE_RE.search(first)


def _declared_table(doc: OntologyDoc) -> str:
    """「# 数据来源」声明的表名；「无」、写成说明句（由数据来源格式检查提示）时返回空。"""
    first = _source_first_line(doc)
    quoted = re.fullmatch(r"`([^`]+)`", first)
    if quoted:
        return quoted.group(1).strip()
    if _declares_none(first):
        return ''
    return first if _is_bare_name(first) else ''


def check_object_data_source(doc: OntologyDoc) -> list:
    first = _source_first_line(doc)
    if not first:
        return []
    if _declares_none(first) or _is_bare_name(first):
        return []
    return [Issue(
        file=_rel(doc), severity='警告', category='数据来源格式',
        message=f'「# 数据来源」首行应只写表名（Sheet 名，逐字相同）或"无"，说明另起一行用 > 开头；'
                f'当前首行会被整行当作表名：{first[:40]}',
        source='规则检查',
    )]


def load_table_headers(ontology_dir: Path) -> dict:
    """工作区的 schema 资料表头 {表名: [列]}；读不到（如缺 openpyxl）时为空，不做列名对账。"""
    return _read_table_headers(ontology_dir.resolve().parent)


def load_table_profiles(ontology_dir: Path) -> dict:
    """与 load_table_headers 同口径的各列取值画像 {表名: 画像}；读不到的表没有画像，类型核验记为未验证。"""
    return _read_table_profiles(ontology_dir.resolve().parent)


def _needs_column(row: dict, columns: dict) -> bool:
    """该属性应在表里有同名列：填了英文名、还没对上，且不是派生属性或非库字段。"""
    key = row.get('英文名称', '').strip()
    if key in ('', '无', '-') or key.lower() in columns:
        return False
    return not any(marker in row.get('属性规则', '') for marker in _NON_STORED_MARKERS)


def _source_declaration(doc: OntologyDoc, by_lower: dict) -> tuple:
    """(声明原文, 绑定到的表名)。首行写成说明句时与后端同口径：按句中反引号标出、
    且真实存在的第一个表名绑定；「无」或没有该段时声明原文为空。"""
    first = _source_first_line(doc)
    if not first or _declares_none(first):
        return '', ''
    declared = _declared_table(doc) or first
    table = by_lower.get(declared.lower(), '')
    if not table and not _is_bare_name(first):
        table = next((by_lower[n.strip().lower()] for n in re.findall(r"`([^`\n]+)`", first)
                      if n.strip().lower() in by_lower), '')
    return declared, table


def check_object_columns(doc: OntologyDoc, tables: dict, missing_text: list | None = None) -> list:
    """存储属性的英文名称必须是所声明数据表的真实列名（与发布包 mapping 同一口径）。

    声明的表不在现有数据表里是错误（发布时该对象会被阻断）；项目里还没有任何数据表时，
    声明无从核对，只提示——多半是凭空写的表名，发布包不会绑定它。missing_text 是已标为
    schema、还没有文本版的资料：这时读不到表头不等于没有数据表，提示等转换，不提示去标 schema。
    """
    declared, table = _source_declaration(doc, {name.lower(): name for name in tables})
    if not declared:
        return []
    if not tables and missing_text:
        return [Issue(
            file=_rel(doc), severity='警告', category='列名对账',
            message=f'「# 数据来源」声明了表「{declared[:40]}」，但 schema 资料'
                    f'{"、".join(Path(rel).name for rel in missing_text[:5])}还没有文本版（转换中、暂不支持或转换失败），'
                    '这次核对不了列名；资料区能看到原因，转好后重新检查',
            source='规则检查',
        )]
    if not tables:
        return [Issue(
            file=_rel(doc), severity='警告', category='列名对账',
            message=f'「# 数据来源」声明了表「{declared[:40]}」，但项目里还没有可核对的数据表'
                    '（schema 表格资料），发布包不会绑定该对象。'
                    '表名来自数据表资料时，把该资料的用途标为 schema；不确定时首行填「无」，不要编造表名',
            source='规则检查',
        )]
    if not table:
        return [Issue(
            file=_rel(doc), severity='错误', category='列名对账',
            message=f'「# 数据来源」声明的表「{declared[:40]}」不在 schema 资料里'
                    f'（现有表：{"、".join(sorted(tables)[:10])}{"…" if len(tables) > 10 else ""}），'
                    '发布时会被阻断：首行改为现有表名（逐字相同），不落库的对象填「无」',
            source='规则检查',
        )]
    if not doc.attribute_rows:
        return []
    columns = {c.lower(): c for c in tables[table]}
    issues, missing = [], []
    if not any(row.get('英文名称', '').strip().lower() in columns for row in doc.attribute_rows):
        issues.append(Issue(
            file=_rel(doc), severity='错误', category='列名对账',
            message=f'表「{table}」没有一列能对上属性英文名称，发布时会被阻断：'
                    '核对「# 数据来源」是否选错了表，或把从库里读取的属性英文名称改为真实列名',
            source='规则检查',
        ))
    for row in doc.attribute_rows:
        key = row.get('英文名称', '').strip()
        # 图导入按主键建节点：主键不论是否标了派生/非库字段，都必须是表里的真实列
        primary = (row.get('主键', '').strip() == '是' and key not in ('', '无', '-')
                   and key.lower() not in columns)
        if not primary and not _needs_column(row, columns):
            continue
        aliases = [a.strip() for a in re.split(r'[,，、]', row.get('属性别名', '')) if a.strip()]
        real = next((columns[a.lower()] for a in aliases if a.lower() in columns), '')
        if real:
            issues.append(Issue(
                file=_rel(doc), severity='错误', category='列名对账',
                message=f'属性「{row.get("中文名称") or key}」的英文名称 {key} 不是表「{table}」的列名，'
                        f'属性别名里的 {real} 才是：英文名称改为 {real}（旧名可留作别名）；'
                        f'若 {real} 其实不是同一字段，从属性别名里删掉它',
                source='规则检查',
            ))
        elif primary:
            issues.append(Issue(
                file=_rel(doc), severity='错误', category='列名对账',
                message=f'主键属性「{row.get("中文名称") or key}」的英文名称 {key} 不是表「{table}」的列名：'
                        '图模式导入按主键建节点，主键对不上列该对象就建不出节点。对象粒度应与所绑表的'
                        '主键一致——把「主键=是」标在表里能唯一标识一行的真实列上，或把英文名称改为真实列名',
                source='规则检查',
            ))
        else:
            missing.append(key)
    if missing:
        issues.append(Issue(
            file=_rel(doc), severity='警告', category='列名对账',
            message=f'{len(missing)} 个属性在表「{table}」里没有同名列：{"、".join(missing[:8])}'
                    f'{"…" if len(missing) > 8 else ""}。从库里读取的属性改为真实列名；'
                    '计算得到的按「派生：由 [[operation名]] 写入」标注；取自文档的常量在属性规则里注明「非库字段」',
            source='规则检查',
        ))
    return issues


# 没写数据表的对象与某张表重合的列数达到这个数就提示候选表（与后端 package_mapping 推断绑定同一门槛）
MIN_CANDIDATE_COLUMNS = 2
MAX_SOURCE_CANDIDATES = 3


def _is_stored_attribute(row: dict) -> bool:
    """写了英文名、也没标成派生或非库字段的属性（落库的列）。"""
    if (row.get('英文名称') or '').strip() in ('', '无', '-'):
        return False
    return not any(marker in row.get('属性规则', '') for marker in _NON_STORED_MARKERS)


def source_candidates(doc: OntologyDoc, tables: dict) -> list:
    """「# 数据来源」是「无」或没写表名的对象 → [(表名, 同名列)]：存储属性英文名与表头同名（不分大小写）
    至少 MIN_CANDIDATE_COLUMNS 列，且含全部主键列（主键不在表里实例身份无从确定，同后端 _match_table），
    按重合列数从多到少。"""
    first = _source_first_line(doc)
    if first and not _declares_none(first):
        return []
    stored = [row for row in doc.attribute_rows if _is_stored_attribute(row)]
    keys = {row['英文名称'].strip().lower(): row['英文名称'].strip() for row in stored}
    primary = {row['英文名称'].strip().lower() for row in stored if row.get('主键', '').strip() == '是'}
    ranked = []
    for name, columns in tables.items():
        lowered = {column.lower() for column in columns}
        same = [keys[key] for key in keys if key in lowered]
        if len(same) >= MIN_CANDIDATE_COLUMNS and primary <= lowered:
            ranked.append((-len(same), name, same))
    return [(name, same) for _, name, same in sorted(ranked)[:MAX_SOURCE_CANDIDATES]]


def check_object_source_candidates(doc: OntologyDoc, tables: dict) -> list:
    """对象没写数据表、属性却和某张 schema 表对得上好几列：提示候选表（只提示，不要求每个对象都绑表）。"""
    candidates = source_candidates(doc, tables)
    if not candidates:
        return []
    listed = '；'.join(f'{name}（{len(same)} 列同名：{"、".join(same[:5])}{"…" if len(same) > 5 else ""}）'
                      for name, same in candidates)
    stated = '写的是「无」' if _source_first_line(doc) else '没有写表名'
    return [Issue(
        file=_rel(doc), severity='警告', category='数据来源候选',
        message=f'「# 数据来源」{stated}，但属性英文名与这些 schema 表的列对得上：{listed}。'
                '是这张表的数据就把首行改为表名（逐字相同）；确实不落库就保留「无」',
        source='规则检查',
    )]


# --- 属性类型：写法合法、与所绑数据表的取值一致（口径见 field_semantics）---

TYPE_ISSUE_CATEGORIES = {'非法类型': '类型非法', '冲突': '类型冲突', '待确认': '类型待确认'}


def object_table(doc: OntologyDoc, tables: dict) -> str:
    """对象「# 数据来源」绑定到的现有表名；未声明或对不上现有表时为空。"""
    return _source_declaration(doc, {name.lower(): name for name in tables})[1]


def assess_object_types(doc: OntologyDoc, tables: dict, profiles: dict) -> list:
    """逐属性的类型验收结论。先判类型写法，再用所绑表该列的取值画像核对；
    没有取值可核对时是「未验证」，并写明原因——不能当作通过。
    column 按表头对应，与类型结论无关：类型写错的属性仍算已映射到该列。"""
    table = object_table(doc, tables)
    headers = {name.lower(): name for name in tables.get(table, [])} if table else {}
    profile = profiles.get(table) if table else None
    columns = {name.lower(): stats for name, stats in (profile or {}).get('columns', {}).items()}
    items = []
    for row in doc.attribute_rows:
        key = row.get('英文名称', '').strip()
        if key in ('', '无', '-') or '类型' not in row:
            continue  # 缺「类型」列由表格格式检查报
        rule = row.get('属性规则', '')
        identity = field_semantics.is_identity_field(row)
        derived = any(marker in rule for marker in _NON_STORED_MARKERS)
        column = headers.get(key.lower(), '')
        _, verdict, reason = field_semantics.assess_type(row.get('类型'), rule, identity, None)
        item = {'object': doc.path.stem, 'field': key, 'name': row.get('中文名称', '').strip(),
                'table': table, 'column': column, 'declared': row.get('类型', '').strip()[:30],
                'inferred': '', 'verdict': verdict, 'reason': reason, 'mixing': '',
                'column_missing': bool(table) and not column and not derived}
        if verdict == '未验证':
            stats = columns.get(key.lower())
            if derived:
                item.update(verdict='不适用', reason='派生或非库字段，不在数据表里')
            elif not table:
                item['reason'] = '对象未绑定现有数据表，取值无从核对'
            elif not column:
                item['reason'] = f'表「{table}」没有 {key} 列'
            elif profile is None:
                item['reason'] = f'表「{table}」的取值未读取（缺解析依赖或文件读不了）'
            elif not profile.get('rows'):
                item['reason'] = f'表「{table}」只有表头、没有数据行，取值无从核对'
            elif stats is None:
                item['reason'] = f'表「{table}」带数据的文件里没有 {key} 列，取值无从核对'
            else:
                _, verdict, reason = field_semantics.assess_type(row.get('类型'), rule, identity, stats)
                item.update(inferred=stats.get('inferred', ''), verdict=verdict, reason=reason,
                            mixing=field_semantics.identity_mixing(stats, rule) if identity else '')
        items.append(item)
    return items


def check_object_types(doc: OntologyDoc, tables: dict, profiles: dict) -> list:
    """类型非法、与取值冲突是错误；无依据的「字符串」、需写明取值含义的布尔等待确认；
    标识列里数字与文本混用等归一化口径需业务确认。逐字段结论用 field_semantics.py types 查看。"""
    issues = []
    for item in assess_object_types(doc, tables, profiles):
        label = f'属性「{item["name"] or item["field"]}」（{item["field"]}'
        label += f'，表「{item["table"]}」列 {item["column"]}）' if item['column'] else '）'
        severity = field_semantics.VERDICT_SEVERITY.get(item['verdict'])
        if severity:
            issues.append(Issue(file=_rel(doc), severity=severity,
                                category=TYPE_ISSUE_CATEGORIES[item['verdict']],
                                message=f'{label}：{item["reason"]}', source='规则检查'))
        if item['mixing']:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='标识混合',
                message=f'{label}是标识字段，{item["mixing"]}：导入与关联时按哪种口径归一化需要业务确认，'
                        f'不要自行补零、去零或改大小写；确认后在属性规则注明「{field_semantics.MIXED_ID_MARKER}：归一化规则」',
                source='规则检查'))
    return issues


def check_object_table(doc: OntologyDoc) -> list:
    if not doc.attribute_rows:
        return [Issue(file=_rel(doc), severity='错误', category='表格缺失',
                      message='对象属性清单中未找到有效表格', source='规则检查')]
    present = set(doc.attribute_rows[0].keys())
    return [
        Issue(file=_rel(doc), severity='错误', category='表格格式',
              message=f'对象属性清单缺少必需列：{col}', source='规则检查')
        for col in OBJECT_REQUIRED_COLUMNS if col not in present
    ]


def check_object_primary_key(doc: OntologyDoc) -> list:
    if not doc.attribute_rows:
        return []
    if not any(row.get('主键', '').strip() == '是' for row in doc.attribute_rows):
        return [Issue(file=_rel(doc), severity='错误', category='主键缺失',
                      message='对象属性清单中没有标注主键=是的属性', source='规则检查')]
    return []


def check_object_links(doc: OntologyDoc, all_docs: dict) -> list:
    return [
        Issue(file=_rel(doc), severity='错误', category='链接失效',
              message=f'Wiki 链接 [[{link}]] 无对应文件', source='规则检查')
        for link in doc.wiki_links if _resolve_link(link, all_docs) is None
    ]


# --- 关联对象的关联字段（与后端 package_mapping._relation_join、图模式导入同一口径）---

# 图关系名与属性英文名的字符集：从括注里取字段候选，再拿两端属性清单裁决
_REL_IDENTIFIER_RE = re.compile(r'[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]*')
_REL_NOTE_RE = re.compile(r'[（(]([^()（）]*)[）)]')
# 括注一侧写成 `表名.字段`（表名、字段可各带反引号）
_REL_PREFIXED_RE = re.compile(
    rf'`?({_REL_IDENTIFIER_RE.pattern})`?\s*\.\s*`?({_REL_IDENTIFIER_RE.pattern})`?')
# 关系端点里指代"本文档对象"的写法；「当前对象名」是旧版抽取模板的字面占位，已写进文档的照认
_CURRENT_OBJECT_ALIASES = ('当前对象', '当前对象名')


def _relation_parts(value: str):
    """关系行 → (源, 关系名, 目标, 括注)；解析不出返回 None。

    括注里的箭头是关联字段声明，不是条目分隔符，所以先把括号段挖出来再按箭头切分。
    """
    notes = []

    def stash(match):
        notes.append(match.group(1).strip())
        return f'\x00{len(notes) - 1}\x00'

    parts = [p.strip() for p in re.split(r'→|->', _REL_NOTE_RE.sub(stash, value))]
    if len(parts) != 3:
        return None

    def restore(text: str) -> str:
        return re.sub(r'\x00(\d+)\x00', lambda m: f'（{notes[int(m.group(1))]}）', text)

    middle = re.fullmatch(r'([^\x00]*)\x00(\d+)\x00', parts[1])
    name = middle.group(1).strip() if middle else restore(parts[1])
    note = notes[int(middle.group(2))] if middle else ''
    return _relation_node(restore(parts[0])), name, _relation_node(restore(parts[2])), note


def _relation_node(value: str) -> str:
    """关系端点：`[[对象]]` 取全名（与后端 package_mapping._relation_node 同一份元模型解析）。"""
    link = mm.parse_link(value)
    return (link.full_name if link else value).strip()


_RELATIONS_HEADING_RE = re.compile(r'^#{1,3}\s+(?:关联对象|关系)\s*[:：]?\s*$')
_RELATION_TABLE_EMPTY = ('', '无', '-', '—', '–', 'n/a')


def _is_relation_placeholder(value: str) -> bool:
    """「关联对象」段里不是关系声明的行：空行、说明、表格、模板占位、「无」。"""
    return not value or value.startswith(('>', '|', '{')) or value in ('无', '-', '—')


def _relation_table_cells(line: str) -> list:
    """关系表一行 → 单元格（保留单元格里的 `\\|` 转义后的竖线）。"""
    return [cell.strip().replace('\\|', '|') for cell in re.split(r'(?<!\\)\|', line.strip().strip('|'))]


def _relation_table_cell(row: dict, *names: str) -> str:
    for name in names:
        if name in row:
            return (row.get(name) or '').strip()
    return ''


def _relation_table_join(value: str) -> str:
    clean = (value or '').strip()
    return '' if clean.lower() in _RELATION_TABLE_EMPTY else clean


def _relation_table_entries(row: dict, stem: str) -> Optional[tuple]:
    """Hub 关系表一行 → (源, 关系名, 目标, 括注)；模板占位或空行返回 None。"""
    name = _relation_table_cell(row, '关系', '关系名')
    target = _relation_table_cell(row, '目标', '目标对象')
    if name.lower() in _RELATION_TABLE_EMPTY or target.lower() in _RELATION_TABLE_EMPTY:
        return None
    if name.startswith('{') or target.startswith('{'):
        return None
    source_join = _relation_table_join(_relation_table_cell(row, '源关联字段'))
    target_join = _relation_table_join(_relation_table_cell(row, '目标关联字段'))
    note = f'{source_join} → {target_join}' if source_join and target_join else ''
    source = stem
    target = _relation_node(target)
    return source, name, target, note


def _object_relations(doc: OntologyDoc, all_docs: Optional[dict] = None) -> list:
    """「# 关联对象」的关系行与「# 关系」成员表 → [(行号, 源, 关系名, 目标, 括注)]。

    行号按整个文件计，便于在问题里指出位置。格式解析不出的行（由发布与下游导入报）、
    模板占位行与发布包关系表的列（源关联字段 → 目标关联字段）一并处理；同一文件里用两种
    写法重复声明同一条关系只保留第一处。
    """
    stem = doc.path.stem
    relations, active = [], False
    seen = set()
    table_headers = None
    expect_rule = False
    for lineno, line in enumerate(doc.raw.split('\n'), start=1):
        if re.match(r'^#{1,3}\s+', line):
            active = bool(_RELATIONS_HEADING_RE.match(line))
            table_headers = None
            expect_rule = False
            continue
        value = line.strip().lstrip('-*').strip()
        if not active:
            continue
        if value.startswith('|'):
            cells = _relation_table_cells(value)
            if table_headers is None:
                table_headers = cells
                expect_rule = True
                continue
            if expect_rule:
                expect_rule = False
                if cells and all(re.fullmatch(r':?-+:?', cell) for cell in cells):
                    continue
            if all(not cell for cell in cells):
                continue
            parsed = _relation_table_entries(dict(zip(table_headers, cells)), stem)
            if parsed is None:
                continue
            source, name, target, note = parsed
        else:
            table_headers = None
            expect_rule = False
            if _is_relation_placeholder(value):
                continue
            parsed = _relation_parts(value)
            if not parsed or any(part.startswith('{') for part in parsed[:3]):
                continue
            source, name, target, note = parsed
        source = stem if source in (*_CURRENT_OBJECT_ALIASES, stem) else source
        target = stem if target in (*_CURRENT_OBJECT_ALIASES, stem) else target
        if all_docs is not None:
            # 端点按元模型解析：`[[对象#锚点]]` 指向对象本身，存量文件名带 `#` 的按全名先匹配
            source, target = (mm.resolve(end, all_docs) or end for end in (source, target))
        identity = (source, name, target, re.sub(r'\s*(?:->|→)\s*', '→', note))
        if identity in seen:
            continue
        seen.add(identity)
        relations.append((lineno, source, name, target, note))
    return relations


def _field_keys(doc: OntologyDoc) -> set:
    """属性英文名清单：关联字段的判据（与发布包 mapping 的 field key 同一列）。"""
    keys = {row.get('英文名称', '').strip() for row in doc.attribute_rows}
    return {key for key in keys if key not in ('', '无', '-')}


def _single_primary_key(doc: OntologyDoc) -> str:
    """单字段主键的英文名；没标主键或是复合主键时为空——复合主键的一部分不是完整连接条件。"""
    keys = [row.get('英文名称', '').strip() for row in doc.attribute_rows
            if row.get('主键', '').strip() == '是']
    return keys[0] if len(keys) == 1 and keys[0] not in ('', '无', '-') else ''


def _relation_names(doc: OntologyDoc, by_lower: dict) -> set:
    """括注里 `表名.字段` 的前缀可以是对象名或「# 数据来源」声明的表名（小写比较）。"""
    return {name.lower() for name in (doc.path.stem, *_source_declaration(doc, by_lower)) if name}


def _join_side(side: str, own: set, other: set) -> str:
    """括注箭头一侧 → 字段名；`表名.字段` 去掉前缀，前缀只认得是另一端的表（方向写反）时不认。"""
    names = _REL_IDENTIFIER_RE.findall(side)
    if len(names) == 1:
        return names[0]
    prefixed = _REL_PREFIXED_RE.fullmatch(side.strip())
    if not prefixed:
        return ''
    prefix = prefixed.group(1).lower()
    if prefix in own or prefix not in other:
        return prefixed.group(2)
    return ''


def _parse_join_note(note: str, source_fields: set, target_fields: set,
                     source_names: set = frozenset(), target_names: set = frozenset()) -> tuple:
    """括注 → (源对象字段, 目标对象字段, 错误说明)。判据是两端属性清单，不是括注的措辞。

    箭头两侧可写成 `表名.字段`；*_names 是两端的对象名与声明表名（小写），用来核对前缀。
    """
    if not note:
        return '', '', ''
    if '→' in note or '->' in note:
        sides = re.split(r'→|->', note)
        if len(sides) != 2:
            return '', '', '的关联字段括注不明确，应写成「关系名（源对象字段 → 目标对象字段）」'
        source_join = _join_side(sides[0], source_names, target_names)
        target_join = _join_side(sides[1], target_names, source_names)
        if not source_join or not target_join:
            return '', '', '的关联字段括注不明确，应写成「关系名（源对象字段 → 目标对象字段）」'
        absent = [name for name, fields in ((source_join, source_fields), (target_join, target_fields))
                  if name not in fields]
        if absent:
            return '', '', (f'声明的关联字段 {source_join} → {target_join} 里，'
                            f'「{"、".join(absent)}」不在对应对象属性清单的「英文名称」列里')
        return source_join, target_join, ''
    # 没有箭头：只认两端清单都有的那一个标识符，取不到就是一句纯说明
    shared = [name for name in _REL_IDENTIFIER_RE.findall(note)
              if name in source_fields and name in target_fields]
    if len(shared) > 1:
        return '', '', '的关联字段括注不明确，应写成「关系名（源对象字段 → 目标对象字段）」'
    return (shared[0], shared[0], '') if shared else ('', '', '')


def _joinable_by_same_name(source_doc: OntologyDoc, target_doc: OntologyDoc) -> bool:
    """未声明关联字段时后端的兜底推断：一端的单字段主键在另一端有同名属性，且只命中一种。"""
    source_fields, target_fields = _field_keys(source_doc), _field_keys(target_doc)
    candidates = set()
    for key, left, right in (
        (_single_primary_key(target_doc), target_fields, source_fields),
        (_single_primary_key(source_doc), source_fields, target_fields),
    ):
        if key and key in left and key in right:
            candidates.add(key)
    return len(candidates) == 1


def check_object_relation_joins(doc: OntologyDoc, all_docs: dict, tables: dict) -> list:
    """「# 关联对象」的关联字段：跨表关系必须声明，声明的字段必须真实存在。

    两端落在同一张数据表时按同一数据行关联，不需要关联字段。跨表时后端只会去找两端同名的
    单字段主键，找不到就整条关系丢弃——图模式导入据此报「找不到关联字段」并跳过这条
    关系。这里按同一规则预判，把问题停在建模阶段，而不是等下游导入后才发现关系没连上。
    """
    by_lower = {name.lower(): name for name in tables}
    stem = doc.path.stem
    issues = []
    for _, source, name, target, note in _object_relations(doc, all_docs):
        other = target if source == stem else source if target == stem else ''
        other_doc = all_docs.get(other)
        if not other or other_doc is None or other_doc.doc_type != 'object':
            continue  # 两端不含当前对象、链接失效：另有检查负责
        source_doc = doc if source == stem else other_doc
        target_doc = doc if target == stem else other_doc
        label = f'关系「{source} -{name}→ {target}」'
        source_join, target_join, error = _parse_join_note(
            note, _field_keys(source_doc), _field_keys(target_doc),
            _relation_names(source_doc, by_lower), _relation_names(target_doc, by_lower))
        if error:
            issues.append(Issue(file=_rel(doc), severity='错误', category='关联字段',
                                message=label + error, source='规则检查'))
            continue
        # 发布支持只在关系的一端声明 join；轻量门禁必须遵守同一契约。
        opposite_joins = set()
        opposite_errors = []
        for opposite_line in other_doc.sections.get('关联对象', '').splitlines():
            opposite = _relation_parts(opposite_line.strip().lstrip('-*').strip())
            if not opposite:
                continue
            left, rel_name, right, rel_note = opposite
            # 对端的端点和本端一样按元模型解析（`[[X#锚点]]`、编码后的文件名），否则带锚点的同一条关系对不上
            left = other if left in (*_CURRENT_OBJECT_ALIASES, other) else (mm.resolve(left, all_docs) or left)
            right = other if right in (*_CURRENT_OBJECT_ALIASES, other) else (mm.resolve(right, all_docs) or right)
            if (left, rel_name, right) != (source, name, target):
                continue
            a, b, err = _parse_join_note(rel_note, _field_keys(source_doc), _field_keys(target_doc))
            if err:
                opposite_errors.append(err)
            if a and b and not err:
                opposite_joins.add((a, b))
        if opposite_errors:
            issues.append(Issue(file=_rel(doc), severity='错误', category='关联字段',
                                message=label + '对端声明无效：' + opposite_errors[0], source='规则检查'))
            continue
        if len(opposite_joins | ({(source_join, target_join)} if source_join else set())) > 1:
            issues.append(Issue(file=_rel(doc), severity='错误', category='关联字段',
                                message=label + '两端声明的关联字段不一致', source='规则检查'))
            continue
        if not source_join and opposite_joins:
            source_join, target_join = next(iter(opposite_joins))
        if source_join and target_join:
            continue
        source_table = _source_declaration(source_doc, by_lower)[0]
        target_table = _source_declaration(target_doc, by_lower)[0]
        if not source_table or not target_table or source_table == target_table:
            continue  # 同表按同一数据行关联；没声明数据来源由列名对账报
        if _joinable_by_same_name(source_doc, target_doc):
            continue
        issues.append(Issue(
            file=_rel(doc), severity='错误', category='关联字段',
            message=f'{label}跨表（{source_table} / {target_table}）且未声明关联字段，'
                    f'两端也没有同名的单字段主键可依据：图模式导入会报「找不到关联字段」'
                    f'并跳过这条关系，发布包里这条关系也连不上。请补成「{name}（源对象字段 → '
                    f'目标对象字段）」，字段用两端属性清单的「英文名称」',
            source='规则检查'))
    return issues


def check_object_duplicate_relations(doc: OntologyDoc, all_docs: dict, tables: dict) -> list:
    """同一文件里把同一条关系写了两遍：发布和数据评测都会拒绝，这里提前指出两处行号。

    同一条关系指源对象、关系名、目标对象和两端关联字段都相同。源对象和目标对象的文件各写
    一次是同一关系的两端描述，后端合并为一条，不在这里报。
    """
    by_lower = {name.lower(): name for name in tables}
    stem = doc.path.stem
    first_lines: dict = {}
    issues = []
    for lineno, source, name, target, note in _object_relations(doc):
        source_doc = doc if source == stem else all_docs.get(source)
        target_doc = doc if target == stem else all_docs.get(target)
        if source_doc is None or target_doc is None:
            continue  # 链接失效另有检查负责
        source_join, target_join, error = _parse_join_note(
            note, _field_keys(source_doc), _field_keys(target_doc),
            _relation_names(source_doc, by_lower), _relation_names(target_doc, by_lower))
        if error:
            continue  # 括注写错由 check_object_relation_joins 报
        identity = tuple(unicodedata.normalize('NFC', part).strip() for part in (source, name, target))
        first = first_lines.setdefault(identity + (source_join, target_join), lineno)
        if first != lineno:
            issues.append(Issue(
                file=_rel(doc), severity='错误', category='重复关系',
                message=f'关系「{source} -{name}→ {target}」在第 {first} 行和第 {lineno} 行重复声明，'
                        f'关联字段也相同：发布和数据评测都会拒绝，请删掉第 {lineno} 行。'
                        f'源对象和目标对象的文件各写一次不算重复',
                source='规则检查'))
    return issues


def check_object_self_relations(doc: OntologyDoc, tables: dict) -> list:
    """自关联（源对象 = 目标对象）必须用括注写出关联字段。

    两端是同一张表，按「同表按同一数据行关联」会把每个节点连到它自己，所以后端跳过未写括注的
    自关联。括注写错由 check_object_relation_joins 报，这里只管没写。
    """
    stem = doc.path.stem
    by_lower = {name.lower(): name for name in tables}
    fields, names = _field_keys(doc), _relation_names(doc, by_lower)
    issues = []
    for _, source, name, target, note in _object_relations(doc):
        if source != stem or target != stem:
            continue
        source_join, target_join, error = _parse_join_note(note, fields, fields, names, names)
        if error or (source_join and target_join):
            continue
        issues.append(Issue(
            file=_rel(doc), severity='警告', category='关联字段',
            message=f'自关联「{stem} -{name}→ {stem}」没有写关联字段括注：两端是同一张表，不写会把每个节点'
                    f'连到它自己，发布包与图模式导入都会跳过这条关系。请写成「{name}（指向方字段 → '
                    '被指向方字段）」，如「直属上级（manager_id → employee_id）」',
            source='规则检查'))
    return issues


def check_relation_join_conflicts(all_docs: dict, tables: dict, check_docs: dict) -> list:
    """同一条关系（源对象, 关系名, 目标对象）在多处声明了不同的关联字段对。

    与后端 package_mapping.graph_relations 同一口径：关系按三元组归并，镜像声明只有一端写括注时
    按该端补齐，不算冲突；两处都写出且不是同一对字段，发布包与图模式导入把各处都跳过（不拦整轮）。
    常见成因是同一对对象之间有两种关联方式却共用了一个关系名。check_docs 之外的文件只作参照，不报。
    """
    by_lower = {name.lower(): name for name in tables}
    declared: dict = {}
    for doc in all_docs.values():
        if doc.doc_type != 'object':
            continue
        stem = doc.path.stem
        for lineno, source, name, target, note in _object_relations(doc, all_docs):
            source_doc, target_doc = all_docs.get(source), all_docs.get(target)
            if not note or stem not in (source, target) or any(
                    end is None or end.doc_type != 'object' for end in (source_doc, target_doc)):
                continue
            source_join, target_join, error = _parse_join_note(
                note, _field_keys(source_doc), _field_keys(target_doc),
                _relation_names(source_doc, by_lower), _relation_names(target_doc, by_lower))
            if error or not (source_join and target_join):
                continue  # 括注写错由 check_object_relation_joins 报
            declared.setdefault((source, name, target), []).append(
                (doc, lineno, f'{source_join} → {target_join}'))
    issues = []
    for (source, name, target), places in declared.items():
        if len({pair for _, _, pair in places}) <= 1:
            continue
        where = '；'.join(f'{doc.path.name} 第 {lineno} 行为 {pair}' for doc, lineno, pair in places)
        message = (f'关系「{source} -{name}→ {target}」在多处声明了不同的关联字段（{where}），'
                   '发布包与图模式导入会跳过这条关系的全部声明。若是两种不同的关联方式（如订单的买方 / '
                   '卖方），每种改用不同的关系名（如「买方」「卖方」）；'
                   '若是同一种，各处改成同一对字段')
        for path in dict.fromkeys(doc.path for doc, _, _ in places):
            if path.stem in check_docs:
                issues.append(Issue(file=_rel(check_docs[path.stem]), severity='警告', category='关联字段',
                                    message=message, source='规则检查'))
    return issues


# --- 跨对象字段等价：操作 / 规则里把两个不同名的标识字段当作同一个值 ---

def declared_join_list(all_docs: dict, tables: dict) -> list:
    """「# 关联对象」括注写出的有效关联字段对（去重），供操作抽取引用与等价检查。"""
    by_lower = {name.lower(): name for name in tables}
    found = set()
    for doc in all_docs.values():
        if doc.doc_type != 'object':
            continue
        for _, source, name, target, note in _object_relations(doc, all_docs):
            source_doc, target_doc = all_docs.get(source), all_docs.get(target)
            if not note or any(end is None or end.doc_type != 'object' for end in (source_doc, target_doc)):
                continue
            source_join, target_join, error = _parse_join_note(
                note, _field_keys(source_doc), _field_keys(target_doc),
                _relation_names(source_doc, by_lower), _relation_names(target_doc, by_lower))
            if source_join and target_join and not error:
                found.add((source, name, target, source_join, target_join))
    return [{'relation': name, 'source': source, 'source_field': source_join,
             'target': target, 'target_field': target_join}
            for source, name, target, source_join, target_join in sorted(found)]


def declared_joins(all_docs: dict, tables: dict) -> set:
    """{(对象, 字段小写, 对象, 字段小写)}，两个方向都在内。"""
    joins = set()
    for join in declared_join_list(all_docs, tables):
        source_field, target_field = join['source_field'].lower(), join['target_field'].lower()
        joins.add((join['source'], source_field, join['target'], target_field))
        joins.add((join['target'], target_field, join['source'], source_field))
    return joins


def _field_index(all_docs: dict, tables: dict):
    """字段引用索引：对象名、对象英文名与所绑表名都可作限定词。"""
    by_lower = {name.lower(): name for name in tables}
    objects = {}
    for stem, doc in all_docs.items():
        if doc.doc_type != 'object':
            continue
        english = doc.sections.get('英文名称', '').strip().split('\n')[0].strip()
        qualifiers = [english] if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', english) else []
        qualifiers += [_declared_table(doc), _source_declaration(doc, by_lower)[1]]
        objects[stem] = {'qualifiers': [q for q in qualifiers if q], 'rows': doc.attribute_rows}
    return field_semantics.build_field_index(objects)


def _body_lines(doc: OntologyDoc):
    """(文件行号, 文本)：跳过开头的 frontmatter 与标题行。"""
    lines = doc.raw.split('\n')
    start = 0
    if lines and lines[0].strip() == '---':
        start = next((i + 1 for i in range(1, len(lines)) if lines[i].strip() == '---'), 0)
    for lineno in range(start, len(lines)):
        if lines[lineno].strip() and not re.match(r'^#{1,6}\s', lines[lineno]):
            yield lineno + 1, lines[lineno]


def check_field_equivalence(doc: OntologyDoc, index, joins: set) -> list:
    """把两个对象里不同名的标识字段当作同一个值核对、关联或据此拦截，必须有关联声明支撑。

    对象之间按什么字段关联只看「# 关联对象」的括注（源字段 → 目标字段）和同名 / 别名字段；
    资料没写的等价关系不能由抽取补出来，更不能写成「对不上就报错 / 拦截」的条件。
    """
    issues = []
    for finding in field_semantics.find_unproven_equivalences(_body_lines(doc), index, joins):
        pair = f'{finding["left"]} 与 {finding["right"]}'
        if finding['pending']:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='字段关联',
                message=f'第 {finding["line"]} 行把 {pair} 当作同一个值，已标待确认：「{finding["text"]}」。'
                        '确认前不得作为拦截或报错条件；业务确认后在对象的「# 关联对象」声明关联字段（源字段 → 目标字段）',
                source='规则检查'))
            continue
        issues.append(Issue(
            file=_rel(doc), severity='错误', category='字段关联',
            message=f'第 {finding["line"]} 行把 {pair} 当作同一个值核对或关联：「{finding["text"]}」，'
                    '两者不同名、不是别名，也没有声明过关联字段。资料确有此关联时，先在对象的「# 关联对象」'
                    '写明「关系名（源字段 → 目标字段）」；资料没有依据时删掉这句，或移到注意事项并标「待确认」，'
                    '不得作为拦截或报错条件',
            source='规则检查'))
    return issues


def check_graph_identifiers(doc: OntologyDoc, tables: dict) -> list:
    """图导入的标识符口径（与后端 package_mapping.GRAPH_IDENTIFIER、consumer 图查询同一字符集）。

    声明了数据表的对象，属性英文名称会成为图节点的属性名，不合规时图模式导入在导入阶段拦下
    整轮 → 错误；关系名成为图关系类型，不合规的那条关系被跳过 → 警告。
    """
    rule = '只能由字母、数字、下划线、汉字组成，且不能以数字开头'
    issues = []
    if _source_declaration(doc, {name.lower(): name for name in tables})[0]:
        bad = [key for key in sorted(_field_keys(doc)) if not _REL_IDENTIFIER_RE.fullmatch(key)]
        if bad:
            issues.append(Issue(
                file=_rel(doc), severity='错误', category='图标识符',
                message=f'属性英文名称 {"、".join(bad[:8])}{"…" if len(bad) > 8 else ""} 不是合法的图属性名'
                        f'（{rule}）：该对象声明了数据表，图模式导入时会拦下整轮。'
                        '从库里读取的属性按真实列名改写；列名本身不合规时请先在数据表侧改名',
                source='规则检查'))
    for _, source, name, target, _ in _object_relations(doc):
        if _REL_IDENTIFIER_RE.fullmatch(name):
            continue
        hint = ('；括注必须紧跟在关系名后面、写在关系名末尾，否则整串都会被当成关系名'
                if re.search(r'[（()）]', name) else '')
        issues.append(Issue(
            file=_rel(doc), severity='警告', category='图标识符',
            message=f'关系「{source} -{name}→ {target}」的关系名「{name}」不是合法的图关系名（{rule}）'
                    f'{hint}：发布包与图模式导入会跳过这条关系',
            source='规则检查'))
    return issues


# 知识包 key 约束：对象/操作/规则/指标/脚本的 key
# 取自文件名 stem，对象字段的 key 取自属性英文名称；不合规时整包渲染被拒
KEY_MAX_LENGTH = 80
_KEY_FORBIDDEN_RE = re.compile(r'[/\\#?&|]')
_KEY_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
KEY_RULE_HINT = f'不超过 {KEY_MAX_LENGTH} 字符，不含 / \\ # ? & |、.. 与换行、制表符等控制字符'
PACKAGE_KEY_LABELS = {'object': '对象', 'operation': '操作', 'rule': '规则', 'metric': '指标'}


def _key_problem(raw: str) -> str:
    """不合规的原因；合规时为空。与 keys.ts validateKey 相同：先做 NFC 规范化并去首尾空白。"""
    key = unicodedata.normalize('NFC', raw or '').strip()
    if len(key) > KEY_MAX_LENGTH:
        return f'超过 {KEY_MAX_LENGTH} 字符'
    if '..' in key:
        return '包含 ..'
    if _KEY_FORBIDDEN_RE.search(key):
        return '包含 / \\ # ? & | 之一'
    if _KEY_CONTROL_RE.search(key):
        return '包含换行、制表符等控制字符'
    return ''


def check_entity_keys(doc: OntologyDoc) -> list:
    """文件名与属性英文名称是知识包里的 key，不合规时发布被拒。动作不进知识包，不查。"""
    label = PACKAGE_KEY_LABELS.get(doc.doc_type)
    if label is None:
        return []
    issues = []
    problem = _key_problem(doc.path.stem)
    if problem:
        issues.append(Issue(
            file=_rel(doc), severity='错误', category='命名约束',
            message=f'{label}文件名「{doc.path.stem[:40]}」{problem}：文件名是知识包的 {label} key，'
                    f'发布时会被拒绝。请改名（{KEY_RULE_HINT}），并同步改掉引用它的 [[链接]]',
            source='规则检查'))
    field_keys = sorted(_field_keys(doc)) if doc.doc_type == 'object' else []
    for key in field_keys:
        problem = _key_problem(key)
        if problem:
            issues.append(Issue(
                file=_rel(doc), severity='错误', category='命名约束',
                message=f'属性英文名称「{key[:40]}」{problem}：它是知识包的字段 key，发布时会被拒绝'
                        f'（{KEY_RULE_HINT}）',
                source='规则检查'))
    return issues


# consumer 导入知识包时的容量上限（consumer 后端 LimitsConfig 默认值，部署可通过环境变量调整）
CONSUMER_OBJECT_MAX = 1000
CONSUMER_OPERATION_MAX = 500
CONSUMER_ATTRIBUTE_MAX = 300
CONSUMER_OPERATION_MAX_CHARS = 30000


def check_package_limits(all_docs: dict, check_docs: dict) -> list:
    """超出 consumer 容量上限的知识包导入时会被拒。数量按全量统计，单文件上限只查 check_docs。"""
    objects = [doc for doc in all_docs.values() if doc.doc_type == 'object']
    operations = [doc for doc in all_docs.values() if doc.doc_type == 'operation']
    issues = []
    for subdir, label, docs, limit in (('object/', '对象', objects, CONSUMER_OBJECT_MAX),
                                       ('operation/', '操作', operations, CONSUMER_OPERATION_MAX)):
        if len(docs) > limit:
            issues.append(Issue(
                file=subdir, severity='警告', category='容量上限',
                message=f'共有 {len(docs)} 个{label}，超过 consumer 单个知识包 {limit} 个的上限，'
                        f'导入 consumer 时会被拒：合并重复或过细的{label}',
                source='规则检查'))
    for doc in check_docs.values():
        if doc.doc_type == 'object' and len(doc.attribute_rows) > CONSUMER_ATTRIBUTE_MAX:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='容量上限',
                message=f'对象有 {len(doc.attribute_rows)} 个属性，超过 consumer 单个对象 '
                        f'{CONSUMER_ATTRIBUTE_MAX} 个的上限，导入 consumer 时会被拒：按业务拆分对象或去掉用不到的属性',
                source='规则检查'))
        elif doc.doc_type == 'operation' and len(doc.raw) > CONSUMER_OPERATION_MAX_CHARS:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='容量上限',
                message=f'操作文档 {len(doc.raw)} 字符，超过 consumer 单个操作 {CONSUMER_OPERATION_MAX_CHARS} '
                        '字符的上限，导入 consumer 时会被拒：拆成子操作，或把实现细节下沉到脚本',
                source='规则检查'))
    return issues


# --- 关联对象的关系名称 ---

_CARDINALITY_WORDS = {'一对一', '一对多', '多对一', '多对多',
                      'onetoone', 'onetomany', 'manytoone', 'manytomany'}
_CARDINALITY_END = r'(?:0|1|n|m|x|\*|0\.\.1|0\.\.\*|1\.\.\*)'
_CARDINALITY_PAIR_RE = re.compile(rf'{_CARDINALITY_END}(?::|-|~|to|对){_CARDINALITY_END}', re.IGNORECASE)
_CARDINALITY_RANGE_RE = re.compile(r'(?:0|1)\.\.(?:1|n|m|x|\*)', re.IGNORECASE)


def _relation_token(value: str) -> str:
    """NFKC、小写、去掉空白与标点符号后的语义串：判断关系名是否重复了端点名称。"""
    text = unicodedata.normalize('NFKC', value).strip().lower()
    return ''.join(ch for ch in text
                   if not ch.isspace() and unicodedata.category(ch)[0] not in 'PS')


def _relation_name_problem(name: str, source: str, target: str) -> str:
    compact = re.sub(r'\s+', '', name).lower()
    if (compact.replace('-', '').replace('_', '') in _CARDINALITY_WORDS
            or _CARDINALITY_PAIR_RE.fullmatch(compact) or _CARDINALITY_RANGE_RE.fullmatch(compact)):
        return f'只写了关系基数「{name}」，基数不是关系谓词'
    token = _relation_token(name)
    for side, endpoint in (('目标', target), ('源', source)):
        endpoint_token = _relation_token(endpoint)
        if len(endpoint_token) >= 2 and endpoint_token in token:
            return f'包含{side}对象名称「{endpoint}」'
    return ''


def check_object_relation_names(doc: OntologyDoc) -> list:
    """「# 关联对象」的关系名只写谓词：不含两端对象名称，也不只写基数。

    建模工作台生成、编辑、优化、融合知识包时按同一规则校验，不合规会被拦下。
    发布包里对象的 key 与标题都取文件名、不带别名，所以端点名称就是两端的文件名。
    """
    issues = []
    for _, source, name, target, _ in _object_relations(doc):
        name = unicodedata.normalize('NFKC', name).strip()
        if not name:
            continue
        problem = _relation_name_problem(name, source, target)
        if not problem:
            continue
        issues.append(Issue(
            file=_rel(doc), severity='警告', category='关系名称',
            message=f'关系「{source} -{name}→ {target}」的关系名{problem}：建模工作台按同一规则校验，'
                    f'在工作台里编辑、优化这个知识包时会被拦下。请只写关系谓词（如「属于」「包含」「适用于」），'
                    f'使「源对象 → 关系名 → 目标对象」连读通顺；两端对象里的这条关系要一起改，'
                    f'同一对对象之间的多条关系用不同谓词区分',
            source='规则检查'))
    return issues


# 派生属性强信号关键词：
# - 属性规则 / 描述任一列出现这些词,说明该属性"被某个 operation 写入"
# - 命中后,属性规则列必须使用规范格式 `派生：由 [[operation名]] 写入[；公式 = 表达式]`
_DERIVED_STRONG_KW = re.compile(
    r'派生|回写|自动生成|系统产出|自动写入'
    r'|由\s*\[\[[^\]]+\]\][^|]*(?:写入|回写|产出|生成)'
)
# 规范格式：派生：由 [[X]]（可顿号串联多个）写入
_DERIVED_CANONICAL = re.compile(
    r'派生[:：]\s*由\s*((?:\[\[[^\]]+\]\][、，,\s]*)+)\s*写入'
)


def check_derived_attribute_markers(doc: OntologyDoc, all_docs: dict) -> list:
    """对象的派生属性标记必须遵循规范格式（CLAUDE.md 派生属性约定）。

    形态级检查：当属性描述或规则中出现派生强信号关键词时，「属性规则」列必须含
    `派生：由 [[operation名]] 写入` 形式。规范命中后再校验括号内 stem 指向 operation 文档。
    跨文档完整性（operation 输出但 object 完全无痕迹）留给 semantic-check 处理。
    """
    if doc.doc_type != 'object':
        return []
    issues = []
    for row in doc.attribute_rows:
        name = row.get('中文名称', '').strip()
        if not name:
            continue
        rule_cell = row.get('属性规则', '').strip()
        desc_cell = row.get('描述', '').strip()
        combined = f'{desc_cell} || {rule_cell}'
        if not _DERIVED_STRONG_KW.search(combined):
            continue
        m = _DERIVED_CANONICAL.search(rule_cell)
        if not m:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='派生标记格式',
                message=(f'属性 "{name}" 在描述或规则中含派生信号（派生/回写/自动生成 等），'
                         f'但「属性规则」列未使用规范格式 `派生：由 [[operation名]] 写入[；公式 = 表达式]`'),
                source='规则检查',
            ))
            continue
        # 规范命中 → 校验每个 [[stem]] 指向 operation
        for link in mm.parse_links(m.group(1)):
            stem = _resolve_link(link.full_name, all_docs) or link.full_name
            target_doc = all_docs.get(stem)
            if target_doc is None:
                continue  # link integrity 已由 check_object_links 处理
            if target_doc.doc_type != 'operation':
                issues.append(Issue(
                    file=_rel(doc), severity='警告', category='派生标记格式',
                    message=(f'属性 "{name}" 派生标记引用 [[{stem}]]，'
                             f'但该文档类型为 {target_doc.doc_type}（应为 operation）'),
                    source='规则检查',
                ))
    return issues


# --- 对象来源（设计 schema-modes 第 2、4 节）：选过对象来源的项目报错误，旧项目只报警告 ---

_DERIVED_TAG = re.compile(r'派生[:：]')
# 派生公式里的聚合：函数写法（SUM(…)）或中文说法（求和、平均、计数……）
_AGGREGATE_FORMULA = re.compile(r'\b(SUM|AVG|COUNT|MAX|MIN)\s*\(|求和|合计|总和|汇总|平均|计数|总数|总量', re.IGNORECASE)


def _mode_severity(mode: dict) -> str:
    return '错误' if mode.get('explicit') else '警告'


def check_derived_tags(doc: OntologyDoc, all_docs: dict, mode: dict) -> list:
    """「派生」标签要写明由哪个操作写入，且链接的是操作文档。链接指不到文件由「链接失效」报，这里不重复。"""
    issues = []
    for row in doc.attribute_rows:
        rule = row.get('属性规则', '')
        match = _DERIVED_TAG.search(rule)
        if not match:
            continue
        name = (row.get('中文名称') or row.get('英文名称') or '').strip()
        formula = rule.split('公式', 1)[1] if '公式' in rule else ''
        if _AGGREGATE_FORMULA.search(formula):
            # 聚合出来的数不是某一行的属性，是指标；只提示，不改（设计 schema-modes.md 第 4 节）
            issues.append(Issue(_rel(doc), '建议', '派生标签',
                                f'属性「{name}」的公式是聚合（求和、平均、计数一类），聚合出来的数通常是指标，'
                                '考虑改写到 ontology/metric/', '规则检查'))
        links = mm.parse_links(re.split(r'[；;]', rule[match.end():], maxsplit=1)[0])
        if not links:
            issues.append(Issue(_rel(doc), _mode_severity(mode), '派生标签',
                                f'属性「{name}」带「派生」标签，但没写由哪个操作写入：'
                                '写成「派生：由 [[操作名]] 写入」', '规则检查'))
            continue
        for link in links:
            stem = _resolve_link(link.full_name, all_docs)
            if stem is not None and all_docs[stem].doc_type != 'operation':
                issues.append(Issue(_rel(doc), _mode_severity(mode), '派生标签',
                                    f'属性「{name}」的「派生」标签链接的 [[{stem}]] 不是操作：'
                                    '写入它的必须是 ontology/operation/ 下的操作', '规则检查'))
    return issues


def operation_object_outputs(all_docs: dict) -> tuple[dict[str, set[str]], set[str]]:
    """汇总全图的对象生产者和最终输出。任一业务入口对外输出，即使子操作也写它，仍是最终结果。"""
    operations = {key: doc.sections for key, doc in all_docs.items() if doc.doc_type == 'operation'}
    objects = {key for key, doc in all_docs.items() if doc.doc_type == 'object'}
    entries = entry_operations(operations)
    produced: dict[str, set[str]] = {}
    for stem, sections in operations.items():
        for target in output_objects(sections, objects):
            produced.setdefault(target, set()).add(stem)
    final = {target for target, makers in produced.items() if makers & entries}
    return produced, final


def check_intermediate_objects(all_docs: dict, check_docs: dict, tables: dict, missing_text: list,
                               mode: dict) -> list:
    """只检查未作为最终结果输出的无表对象。没写来源或对不上表时，等数据表读全再判。"""
    produced, final = operation_object_outputs(all_docs)
    readable = bool(tables) and not missing_text
    issues = []
    for target in sorted(produced.keys() - final):
        operations = produced[target]
        if target not in check_docs and not any(stem in check_docs for stem in operations):
            continue
        doc = all_docs[target]
        first = _source_first_line(doc)
        if _declares_none(first):
            reason = '数据来源写的是「无」'
        elif not readable or (first and object_table(doc, tables)):
            continue
        else:
            reason = f'数据来源「{first[:40]}」对不上任何数据表' if first else '没写数据来源'
        listed = '、'.join(f'[[{stem}]]' for stem in sorted(operations)[:5]) + ('…' if len(operations) > 5 else '')
        issues.append(Issue(_rel(doc), _mode_severity(mode), '中间态对象',
                            f'对象没有数据表（{reason}），由 {listed} 输出，未见业务入口声明为最终输出。'
                            '内部临时结果只写进操作的「输出」。若是最终业务结果，请核对调用关系和入口操作的'
                            '「输出数据的对象」或「输出」声明。', '规则检查'))
    return issues


def check_schema_correspondence(ontology_dir: Path, check_docs: dict, tables: dict, missing_text: list,
                                mode: dict) -> list:
    """schema 模式：表 ↔ 对象、列 ↔ 属性一一对应（schema_reconcile.schema_correspondence），全部是错误。
    只检查部分文档时，对象上的问题只报这些文档的；表上的问题（没有对象、被多个对象绑定）照报。"""
    if mode.get('mode') != 'schema':
        return []
    problems = schema_reconcile.schema_correspondence(ontology_dir.resolve().parent, tables, missing_text)
    return [Issue(problem['file'], '错误', 'schema 对应', problem['message'], '规则检查')
            for problem in problems if not problem['object'] or problem['object'] in check_docs]


# --- Operation checks ---
# 子 operation 调用点与「与operation的关联」行的解析见 operation_relations.py（脚本绑定与导出共用）


def check_operation_structure(doc: OntologyDoc) -> list:
    issues = []
    for s in OPERATION_REQUIRED_SECTIONS:
        if s not in doc.sections:
            issues.append(Issue(file=_rel(doc), severity='错误', category='结构缺失',
                                message=f'缺少必需章节：# {s}', source='规则检查'))
            continue
        content = doc.sections[s].strip()
        if '{待填写' in content:
            issues.append(Issue(file=_rel(doc), severity='警告', category='占位未替换',
                                message=f'章节 # {s} 仍含占位符 {{待填写...}}',
                                source='规则检查'))
    return issues


def check_operation_table(doc: OntologyDoc) -> list:
    issues = []
    if '输入' in doc.sections:
        if not doc.input_rows:
            # Check if it says '无'
            content = doc.sections.get('输入', '').strip()
            if content and content != '无' and '无' not in content.split('\n')[0]:
                issues.append(Issue(file=_rel(doc), severity='警告', category='表格缺失',
                                    message='输入章节中未找到有效表格', source='规则检查'))
        else:
            present = set(doc.input_rows[0].keys())
            for col in OPERATION_INPUT_REQUIRED_COLUMNS:
                if col not in present:
                    issues.append(Issue(file=_rel(doc), severity='警告', category='表格格式',
                                        message=f'输入表格缺少列：{col}', source='规则检查'))
    if '输出' in doc.sections:
        if not doc.output_rows:
            content = doc.sections.get('输出', '').strip()
            if content and content != '无' and '无' not in content.split('\n')[0]:
                issues.append(Issue(file=_rel(doc), severity='警告', category='表格缺失',
                                    message='输出章节中未找到有效表格', source='规则检查'))
        else:
            present = set(doc.output_rows[0].keys())
            for col in OPERATION_OUTPUT_REQUIRED_COLUMNS:
                if col not in present:
                    issues.append(Issue(file=_rel(doc), severity='警告', category='表格格式',
                                        message=f'输出表格缺少列：{col}', source='规则检查'))
    return issues


def check_operation_links(doc: OntologyDoc, all_docs: dict) -> list:
    return [
        Issue(file=_rel(doc), severity='错误', category='链接失效',
              message=f'Wiki 链接 [[{link}]] 无对应文件', source='规则检查')
        for link in doc.wiki_links if _resolve_link(link, all_docs) is None
    ]


def _operations_calling(stem: str, all_docs: dict) -> set:
    """在「与operation的关联 → 调用operation」里写了 stem 的 operation。"""
    callers = set()
    for key, other in all_docs.items():
        if other.doc_type != 'operation':
            continue
        if stem in _called_operation_stems(other.sections.get('与operation的关联', '')):
            callers.add(key)
    return callers


def check_operation_standalone(doc: OntologyDoc, all_docs: dict) -> list:
    """「可单独调用」只能填 是 / 否，且只对子操作有意义（决定 consumer 能否单独执行它）。

    标「是」的子操作会有自己的脚本被 consumer 直接选中执行；父 operation 在调用它之前有停止条件
    （输入检查、前置判断等）时，单独执行会跳过这些检查。
    """
    relation = parse_relation(doc.raw)
    if not relation.standalone:
        return []
    if standalone_flag(relation) is None:
        return [Issue(file=_rel(doc), severity='错误', category='流程关联不完整',
                      message=f'与operation的关联 → 可单独调用 只能填「是」或「否」，现在是「{relation.standalone}」',
                      source='规则检查')]
    stem = doc.path.stem
    parents = set(relation.callers) | _operations_calling(stem, all_docs)
    if standalone_flag(relation) and not parents:
        return [Issue(file=_rel(doc), severity='建议', category='流程关联不完整',
                      message='本operation没有父operation（被operation调用 为无），「可单独调用」只对子操作有意义，可以删掉这一行',
                      source='规则检查')]
    issues = []
    for parent in sorted(parents):
        parent_doc = all_docs.get(parent)
        if standalone_flag(relation) and parent_doc is not None and stops_before_call(parent_doc.raw, stem):
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='流程关联不完整',
                message=(
                    f'本operation标了「可单独调用 > 是」，但「{parent}」在调用它之前有停止条件（输入检查、前置判断等）：'
                    f'consumer 直接执行本operation的脚本时会跳过这些检查，结论可能与走完整流程不一致。'
                    f'除非本operation的脚本也执行这些检查，请改为「可单独调用 > 否」，由「{parent}」的脚本统一执行'
                ),
                source='规则检查'))
    return issues


def check_operation_sub_refs(doc: OntologyDoc, all_docs: dict) -> list:
    """Check sub-operation calls and the bidirectional contract with 与operation的关联.

    Forward: 调用[[X]]逻辑文档 in 逻辑描述 → X 必须在 与operation的关联 → 调用operation 行
    Reverse: 调用operation 行声明的 [[X]] → 必须在 逻辑描述 中被实际 调用[[X]]逻辑文档
    """
    issues = []
    operation = doc.sections.get('逻辑描述', '')
    flow_section = doc.sections.get('与operation的关联', '')
    called_operation_stems = _called_operation_stems(flow_section)
    called_refs = set(_extract_sub_operation_refs(operation))

    # Forward
    for ref in _extract_sub_operation_refs(operation):
        if ref not in all_docs:
            issues.append(Issue(file=_rel(doc), severity='错误', category='引用失效',
                                message=f'逻辑描述中调用的子operation "{ref}" 无对应文件',
                                source='规则检查'))
        elif ref not in called_operation_stems:
            issues.append(Issue(file=_rel(doc), severity='警告', category='链接缺失',
                                message=f'子operation "{ref}" 在逻辑描述中被调用，但未在 与operation的关联 → 调用operation 中列出',
                                source='规则检查'))

    # Reverse
    for declared in called_operation_stems:
        if declared not in called_refs:
            issues.append(Issue(file=_rel(doc), severity='警告', category='链接冗余',
                                message=f'子operation "{declared}" 在 与operation的关联 → 调用operation 中声明，但逻辑描述中未实际调用（格式：调用[[{declared}]]逻辑文档）',
                                source='规则检查'))
    return issues


def check_operation_caller_refs(doc: OntologyDoc, all_docs: dict) -> list:
    """Check the bidirectional contract for 被operation调用.

    For each parent P declared in D.被operation调用, P must satisfy ONE of:
    - P.调用operation contains [[D]]
    - P.逻辑描述 contains 调用[[D]]逻辑文档

    若两者都不满足，本 operation 实际不是 P 的子例程，应改写成"无（…触发方式…）"。
    """
    issues = []
    flow_section = doc.sections.get('与operation的关联', '')
    declared_parents = _caller_operation_stems(flow_section)
    d_stem = doc.path.stem

    for parent_stem in declared_parents:
        parent_doc = all_docs.get(parent_stem)
        if parent_doc is None:
            # 链接失效已由 check_operation_flow_refs 报，不重复
            continue
        if parent_doc.doc_type != 'operation':
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='流程关联不完整',
                message=f'被operation调用 中声明的父 [[{parent_stem}]] 不是 operation 文档',
                source='规则检查'))
            continue
        parent_flow = parent_doc.sections.get('与operation的关联', '')
        parent_operation = parent_doc.sections.get('逻辑描述', '')
        parent_called_stems = _called_operation_stems(parent_flow)
        parent_invocations = set(_extract_sub_operation_refs(parent_operation))
        if d_stem not in parent_called_stems and d_stem not in parent_invocations:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='流程关联不完整',
                message=(
                    f'被operation调用 声明父 [[{parent_stem}]]，但 [[{parent_stem}]] 既未在 调用operation 中列出本operation，'
                    f'也未在 逻辑描述 中出现 "调用[[{d_stem}]]逻辑文档"——若本operation由独立触发'
                    f'（异步回调 / 定时任务 / 用户直接发起 / 接口直接触发），应改填 "无（…触发方式…）"'
                ),
                source='规则检查'))
    return issues



def check_operation_flow_refs(doc: OntologyDoc, all_docs: dict) -> list:
    """Check that flow references in the flow association section have corresponding files."""
    issues = []
    flow_section = doc.sections.get('与operation的关联', '')
    for link in mm.parse_links(flow_section):
        stem = link.full_name
        if link.name in mm.EMPTY_TARGETS or not stem:
            continue
        if _resolve_link(stem, all_docs) is None:
            issues.append(Issue(file=_rel(doc), severity='警告', category='链接失效',
                                message=f'流程关联中引用的流程 [[{stem}]] 无对应文件',
                                source='规则检查'))
    return issues


def check_branch_completeness(doc: OntologyDoc) -> list:
    """Check decision points in operation for missing branches."""
    issues = []
    operation = doc.sections.get('逻辑描述', '')
    if not operation:
        return []

    lines = operation.split('\n')
    for i, line in enumerate(lines):
        stripped = line.strip()
        # Detect decision points: lines containing 判断/若...？
        if re.search(r'判断.*？', stripped) or stripped.endswith('？'):
            # Collect branches: look for subsequent lines starting with - 若
            branches = []
            for j in range(i + 1, min(i + 20, len(lines))):
                branch_match = re.match(r'\s*[-•]\s*若\s*(.+?)[:：]', lines[j])
                if branch_match:
                    branches.append(branch_match.group(1).strip())
                elif lines[j].strip() and not lines[j].strip().startswith('-') and not lines[j].strip().startswith('•'):
                    break  # no longer in branch block

            if len(branches) == 0:
                issues.append(Issue(
                    file=_rel(doc), severity='警告', category='分支缺失',
                    message=f'判断节点「{stripped.rstrip("？")}」未定义任何分支',
                    source='规则检查'))
            elif len(branches) == 1:
                issues.append(Issue(
                    file=_rel(doc), severity='警告', category='分支缺失',
                    message=f'判断节点「{stripped.rstrip("？")}」仅定义 1 个分支（{branches[0]}），可能缺少其他分支',
                    source='规则检查'))
            else:
                # Check for default/fallback branch
                has_default = any(re.search(r'其他|否则|默认|else|otherwise', b, re.IGNORECASE) for b in branches)
                if not has_default:
                    issues.append(Issue(
                        file=_rel(doc), severity='建议', category='分支缺失',
                        message=f'判断节点「{stripped.rstrip("？")}」有 {len(branches)} 个分支，但无兜底/默认分支',
                        source='规则检查'))
    return issues


def check_sub_operation_contract(doc: OntologyDoc, all_docs: dict) -> list:
    """Check if sub-operation calls satisfy input/output contracts."""
    issues = []
    operation = doc.sections.get('逻辑描述', '')
    if not operation:
        return []

    sub_refs = _extract_sub_operation_refs(operation)
    for ref in sub_refs:
        sub_doc = all_docs.get(ref)
        if sub_doc is None or sub_doc.doc_type != 'operation':
            continue  # broken link is caught by other checks

        caller_inputs = {row.get('参数名称', '').strip() for row in doc.input_rows if row.get('参数名称', '').strip()}
        caller_outputs = {row.get('参数名称', '').strip() for row in doc.output_rows if row.get('参数名称', '').strip()}
        caller_available = caller_inputs | caller_outputs

        sub_inputs = {row.get('参数名称', '').strip() for row in sub_doc.input_rows if row.get('参数名称', '').strip()}
        sub_outputs = {row.get('参数名称', '').strip() for row in sub_doc.output_rows if row.get('参数名称', '').strip()}

        missing = sub_inputs - caller_available
        if missing:
            issues.append(Issue(
                file=_rel(doc), severity='警告', category='契约不匹配',
                message=f'调用子流程[[{ref}]]，其需要输入 {sorted(missing)}，但当前流程的输入/输出中未定义这些参数',
                source='规则检查'))

        if sub_outputs and not (sub_outputs & caller_available):
            issues.append(Issue(
                file=_rel(doc), severity='建议', category='契约不匹配',
                message=f'子流程[[{ref}]]有输出 {sorted(sub_outputs)}，但当前流程未引用任何一个',
                source='规则检查'))

    return issues


# --- Action checks ---

def check_action_structure(doc: OntologyDoc) -> list:
    issues = []
    for s in ACTION_REQUIRED_SECTIONS:
        if s not in doc.sections:
            issues.append(Issue(file=_rel(doc), severity='错误', category='结构缺失',
                                message=f'缺少必需章节：# {s}', source='规则检查'))
            continue
        content = doc.sections[s].strip()
        if not content:
            issues.append(Issue(file=_rel(doc), severity='警告', category='内容为空',
                                message=f'章节 # {s} 内容为空', source='规则检查'))
        elif content == '{待补充}' or content.startswith('{待补充}'):
            issues.append(Issue(file=_rel(doc), severity='建议', category='待补充',
                                message=f'章节 # {s} 标注为待补充，请确认后填写',
                                source='规则检查'))
        elif '{待填写' in content:
            issues.append(Issue(file=_rel(doc), severity='警告', category='占位未替换',
                                message=f'章节 # {s} 仍含占位符 {{待填写...}}',
                                source='规则检查'))
    return issues


def check_action_orphan(doc: OntologyDoc, all_docs: dict) -> list:
    """Warn if an action file is not referenced by any operation document."""
    action_stem = doc.path.stem
    for other_doc in all_docs.values():
        if other_doc.doc_type == 'operation' and any(
                _resolve_link(link, all_docs) == action_stem for link in other_doc.wiki_links):
            return []
    return [Issue(file=_rel(doc), severity='建议', category='孤立动作',
                  message=f'动作 "{action_stem}" 未被任何逻辑文档引用', source='规则检查')]


# --- Cross-doc checks ---

def build_term_map(all_docs: dict) -> dict:
    """Build {object_stem: set(attribute_names)} from all object docs.

    Includes Chinese names, English names, and aliases so that operation docs
    referencing fields by English name (e.g. [[订单]].order_status) are
    correctly matched against the object's attribute table.
    """
    result = {}
    for stem, doc in all_docs.items():
        if doc.doc_type != 'object' or not doc.attribute_rows:
            continue
        names: set = set()
        for row in doc.attribute_rows:
            cn = row.get('中文名称', '').strip()
            en = row.get('英文名称', '').strip()
            alias = row.get('属性别名', '').strip()
            if cn:
                names.add(cn)
            if en:
                names.add(en)
            for a in alias.split(','):
                a = a.strip()
                if a and a != '无':
                    names.add(a)
        result[stem] = names
    return result


# --- Mock data checks ---

def _extract_object_refs(doc: OntologyDoc) -> list:
    """For an object, collect attribute names whose type is 对象引用 together with their target object(s).

    Returns list of (attribute_中文名称, [target_stem, ...]).
    Target stems are resolved by scanning 关联对象 section for [[X]] links and by matching the description.
    """
    refs = []
    if doc.doc_type != 'object':
        return refs
    for row in doc.attribute_rows:
        type_cell = row.get('类型', '').strip()
        if '对象引用' not in type_cell:
            continue
        name = row.get('中文名称', '').strip()
        desc = row.get('描述', '')
        # Extract target stems from description or type column
        candidates = [link.full_name for link in mm.parse_links(desc + ' ' + type_cell) if '/' not in link.target]
        if name and candidates:
            refs.append((name, [c.strip() for c in candidates]))
    # Also infer from 关联对象 lines when available — only when attribute name exactly
    # equals a linked stem (substring match caused "顾客" to wrongly match "顾客服务").
    relation_section = doc.sections.get('关联对象', '')
    linked_stems = set()
    for link in mm.parse_links(relation_section):
        if '/' not in link.target:
            linked_stems.update((link.full_name, link.name))
    for row in doc.attribute_rows:
        name = row.get('中文名称', '').strip()
        if not name or name not in linked_stems:
            continue
        if not any(r[0] == name for r in refs):
            refs.append((name, [name]))
    return refs


def _parse_mock_tables(path: Path) -> dict:
    """Parse a mock data file. Only 正常数据 participates in rule checks."""
    if not path.exists():
        return {}
    raw = path.read_text(encoding='utf-8')
    sections = extract_sections(raw)
    # 章节名随范式升级迁移（ADR-0004）：旧文档章节读取时归一为新名
    if '与logic的关联' in sections and '与operation的关联' not in sections:
        sections['与operation的关联'] = sections.pop('与logic的关联')
    result = {}
    table = parse_markdown_table(sections.get('正常数据', ''))
    if not table:
        body_lines = []
        in_body = False
        for line in raw.split('\n'):
            if re.match(r'^#\s+', line):
                in_body = True
                continue
            if in_body and re.match(r'^#{1,6}\s+', line):
                break
            if in_body:
                body_lines.append(line)
        table = parse_markdown_table('\n'.join(body_lines))
    if table:
        result['正常'] = table
    return result


def _find_primary_key(obj_doc: OntologyDoc) -> str:
    for row in obj_doc.attribute_rows:
        if row.get('主键', '').strip() == '是':
            return row.get('中文名称', '').strip()
    return ''


def _find_primary_keys(obj_doc: OntologyDoc) -> list:
    """All 主键=是 columns in declaration order; several columns form a composite key."""
    keys = []
    for row in obj_doc.attribute_rows:
        name = row.get('中文名称', '').strip()
        if row.get('主键', '').strip() == '是' and name:
            keys.append(name)
    return keys


def check_mock_data(all_docs: dict, mock_dir: Path) -> list:
    """Rule-level mock data checks: primary-key uniqueness + foreign-key integrity.

    Mock data is normal-only. Older non-normal sections, if present, are ignored
    for compatibility instead of being treated as valid data.
    """
    issues = []
    if not mock_dir.exists():
        return issues

    mocks = {}
    for f in sorted(mock_dir.glob('*.md')):
        mocks[f.stem] = (f, _parse_mock_tables(f))

    # Primary-key uniqueness (per object, normal rows only)
    for stem, (path, tables) in mocks.items():
        obj_doc = all_docs.get(stem)
        if obj_doc is None or obj_doc.doc_type != 'object':
            continue
        pk_cols = _find_primary_keys(obj_doc)
        if not pk_cols:
            continue
        pk = ', '.join(pk_cols)
        seen = {}
        for label, rows in tables.items():
            for row in rows:
                key = tuple(row.get(col, '').strip() for col in pk_cols)
                if not all(key):
                    continue
                if key in seen:
                    issues.append(Issue(
                        file=f'data-mock/{stem}.md', severity='错误', category='主键重复',
                        message=f'主键 "{pk}" 的值 "{", ".join(key)}" 在 {seen[key]} 与 {label}数据 中同时出现',
                        source='规则检查'))
                else:
                    seen[key] = f'{label}数据'

    # Foreign-key integrity: for each object ref attribute, check normal rows point to valid target pk values
    for stem, (path, tables) in mocks.items():
        obj_doc = all_docs.get(stem)
        if obj_doc is None or obj_doc.doc_type != 'object':
            continue
        refs = _extract_object_refs(obj_doc)
        if not refs:
            continue
        for attr_name, target_stems in refs:
            for target_stem in target_stems:
                target_doc = all_docs.get(target_stem)
                if target_doc is None or target_doc.doc_type != 'object':
                    continue
                _, target_mock = mocks.get(target_stem, (None, {}))
                target_pk = _find_primary_key(target_doc)
                if not target_pk:
                    continue
                valid_values = set()
                for row in target_mock.get('正常', []):
                    v = row.get(target_pk, '').strip()
                    if v:
                        valid_values.add(v)
                if not valid_values:
                    continue  # no target data to check against
                for idx, row in enumerate(tables.get('正常', []), start=1):
                    val = row.get(attr_name, '').strip()
                    if not val or val == '无':
                        continue
                    if val not in valid_values:
                        issues.append(Issue(
                            file=f'data-mock/{stem}.md', severity='警告', category='外键缺失',
                            message=f'正常数据 第 {idx} 行 "{attr_name}"={val} 在 [[{target_stem}]] 的主键"{target_pk}"取值中不存在',
                            source='规则检查'))
    return issues


def check_terminology(operation_doc: OntologyDoc, term_map: dict) -> list:
    """Check field accesses `[[Object]].fieldName` reference attributes that exist on that object.

    Only `.fieldName` access patterns are validated. Quoted strings on the same line
    (typically enum values like "已下线" or "BEV") are ignored — they are values, not
    field names, and treating them as field-name references caused widespread false
    positives.
    """
    issues = []
    operation = operation_doc.sections.get('逻辑描述', '')
    for line in operation.split('\n'):
        obj_refs = [mm.resolve(link, term_map) for link in mm.parse_links(line)]
        obj_refs = [ref for ref in obj_refs if ref]

        for obj_name in obj_refs:
            known = term_map[obj_name]
            obj_field_refs = re.findall(
                r'\[\[' + re.escape(obj_name) + r'\]\]\.([^\s.=!<>;,()（）、，；：\[\]"]+)',
                line,
            )
            for field_name in obj_field_refs:
                if field_name not in known:
                    issues.append(Issue(
                        file=_rel(operation_doc), severity='警告', category='术语不一致',
                        message=f'逻辑描述访问字段 ".{field_name}" 在 [[{obj_name}]] 中未定义',
                        source='规则检查',
                    ))
    return issues


def _solver_evaluator_scripts(ontology_dir: Path) -> set[str]:
    """Return script filenames under `ontology/scripts/` referenced as solver evaluators in `ontology/solver/`."""
    solver_dir = ontology_dir / "solver"
    if not solver_dir.is_dir() or solver_dir.is_symlink():
        return set()
    names: set[str] = set()
    for yml in solver_dir.rglob("*.yaml"):
        if yml.is_symlink() or not yml.is_file():
            continue
        try:
            text = yml.read_text(encoding="utf-8")
        except OSError:
            continue
        for match in re.findall(r"(?:ontology/)?scripts/([A-Za-z0-9_.-]+\.py)\b", text):
            names.add(match)
    return names


def check_scripts(ontology_dir: Path) -> list:
    """Validate executable scripts before a workspace can be published (skipping solver evaluators)."""
    scripts_dir = ontology_dir / "scripts"
    issues = []
    if not scripts_dir.is_dir():
        return issues
    solver_evaluators = _solver_evaluator_scripts(ontology_dir)
    for path in sorted(scripts_dir.glob("*.py")):
        if path.name.startswith("_"):
            continue
        rel = path.relative_to(ontology_dir).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            issues.append(Issue(str(rel), "错误", "脚本契约", f"Python 脚本无法解析：{exc}", "规则检查"))
            continue
        has_solver_context = (
            (ontology_dir / "solver").is_dir()
            and "__main__" not in source
            and any(
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "SOLVER_CONTEXT" for t in node.targets)
                for node in tree.body
            )
        )
        if path.name in solver_evaluators or has_solver_context:
            continue
        calls = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"
            ):
                calls.append(node)
        executable = "__main__" in source
        if executable and ("argparse" not in source or not any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "ArgumentParser" for node in ast.walk(tree)
        )):
            issues.append(Issue(str(rel), "错误", "脚本契约", "可执行脚本必须使用 argparse.ArgumentParser", "规则检查"))
        doc = ast.get_docstring(tree) or ""
        if "输入参数" not in doc or "输出" not in doc:
            issues.append(Issue(str(rel), "错误", "脚本契约", "头部注释必须包含输入参数和输出字段", "规则检查"))
        for call in calls:
            flags = []
            for arg in call.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    flags.append(arg.value)
            if not any(flag.startswith("--") for flag in flags):
                issues.append(Issue(str(rel), "错误", "脚本契约", "argparse 参数必须声明长选项 flag", "规则检查"))
        if executable and "json.dumps" not in source:
            issues.append(Issue(str(rel), "错误", "脚本契约", "CLI stdout 必须输出单个 JSON 结果", "规则检查"))
        # 与知识包导出同一实现：头部「输入参数」与 argparse 的名称、类型、必填须一一对应
        try:
            parse_script_contract(source)
        except ScriptContractError as exc:
            issues.append(Issue(str(rel), "错误", "脚本契约", str(exc), "规则检查"))
    # 同样与导出同一实现：每个 operation 只对外一个脚本、子操作与主操作脚本的覆盖关系、描述符与 .py 同步
    for file, severity, message in descriptor_issues(ontology_dir):
        issues.append(Issue(file, severity, "脚本契约", message, "规则检查"))
    return issues



# 脚本安全：逐字匹配整份源码（含注释与字符串），命中即拒绝该脚本。
# re.ASCII 让 \b 只按 ASCII 判单词边界。
SCRIPT_MAX_CHARS = 100_000
_SCRIPT_FORBIDDEN_RULES = (
    (r'\b(?:import|from)\s+subprocess\b|\bsubprocess\s*\.', 'subprocess'),
    (r'\b(?:import|from)\s+(?:ctypes|multiprocessing|pickle|marshal)\b', '高风险模块（ctypes / multiprocessing / pickle / marshal）'),
    (r'\b(?:import|from)\s+(?:requests|httpx|aiohttp|socket)\b|\bfrom\s+urllib\.request\b|\burlopen\s*\(',
     '网络访问（requests / httpx / aiohttp / socket / urllib.request）'),
    (r'\bos\s*\.\s*(?:system|popen|spawn\w*)\s*\(', '系统命令（os.system / os.popen / os.spawn*）'),
    (r'\bshutil\s*\.\s*rmtree\s*\(', '递归删除（shutil.rmtree）'),
)
_SCRIPT_FORBIDDEN = tuple(
    (re.compile(pattern, re.ASCII), label) for pattern, label in _SCRIPT_FORBIDDEN_RULES
)
# script-safety.ts 判文件写入的正则：同一行 open( 之后任一以 w/a/x/+ 开头的字符串都会命中，
# 会把 encoding="ascii" 之类误判成写模式。这里用语法树判真实的写模式，正则只用来提示误判
_SCRIPT_WRITE_RE = re.compile(r'\bopen\s*\([^\n]*,[^\n]*["\'][wax+][^"\']*["\']', re.ASCII)
_DYNAMIC_EXECUTION = {'eval', 'exec', 'compile', '__import__'}


def _write_mode_open(node: ast.Call) -> bool:
    """open / io.open / codecs.open 的第 2 个位置参数、Path.open 的第 1 个位置参数或 mode= 是写模式。"""
    func = node.func
    if isinstance(func, ast.Name) and func.id == 'open':
        index = 1
    elif isinstance(func, ast.Attribute) and func.attr == 'open':
        module = func.value.id if isinstance(func.value, ast.Name) else ''
        index = 1 if module in ('io', 'codecs', 'builtins') else 0
    else:
        return False
    mode = next((kw.value for kw in node.keywords if kw.arg == 'mode'),
                node.args[index] if len(node.args) > index else None)
    return (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
            and any(flag in mode.value for flag in 'wax+'))


def _dynamic_execution(node: ast.Call) -> bool:
    """eval/exec/compile/__import__ 及 builtins.xxx 写法；re.compile 这类模块方法不算。"""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _DYNAMIC_EXECUTION
    return (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
            and func.value.id in ('builtins', '__builtins__') and func.attr in _DYNAMIC_EXECUTION)


def check_script_safety(ontology_dir: Path) -> list:
    """ontology/scripts/*.py 不得出现 modeling 导入时会被拒绝的写法，文件名须是合规的知识包 key。

    含 _ 开头的辅助模块：它们同样进知识包、同样被校验。
    """
    scripts_dir = ontology_dir / 'scripts'
    if not scripts_dir.is_dir():
        return []
    issues = []
    for path in sorted(scripts_dir.glob('*.py')):
        rel = path.relative_to(ontology_dir).as_posix()
        problem = _key_problem(path.stem)
        if problem:
            issues.append(Issue(
                rel, '错误', '命名约束',
                f'脚本文件名「{path.stem[:40]}」{problem}：文件名是知识包的脚本 key，发布时会被拒绝（{KEY_RULE_HINT}）',
                '规则检查'))
        try:
            source = path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue  # 读不了由 check_scripts 报
        labels = [label for pattern, label in _SCRIPT_FORBIDDEN if pattern.search(source)]
        if len(source) > SCRIPT_MAX_CHARS:
            labels.insert(0, f'超长源码（{len(source)} 字符，上限 {SCRIPT_MAX_CHARS}）')
        calls = []
        try:
            calls = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)]
        except SyntaxError:
            pass  # 语法错误由 check_scripts 报
        writes = any(_write_mode_open(call) for call in calls)
        if writes:
            labels.append('文件写入（写模式 open）')
        if any(_dynamic_execution(call) for call in calls):
            labels.append('动态执行（eval / exec / compile / __import__）')
        for label in labels:
            issues.append(Issue(
                rel, '错误', '脚本安全',
                f'使用了「{label}」，modeling 导入知识包时会被拒绝。脚本只做纯计算：数据由调用方经 CLI 参数传入，'
                '结果以单个 JSON 写到 stdout，不起子进程、不联网、不写文件、不动态执行代码',
                '规则检查'))
        if not writes and _SCRIPT_WRITE_RE.search(source):
            line = next(text.strip() for text in source.splitlines() if _SCRIPT_WRITE_RE.search(text))
            issues.append(Issue(
                rel, '警告', '脚本安全',
                f'「{line[:60]}」不是写文件，但 modeling 侧的安全正则会把同一行 open( 之后以 w/a/x/+ 开头的'
                '字符串（如 encoding="ascii"）当成写模式而拒绝脚本：把这类参数挪到 open 调用之外的行，'
                '或改用其他写法',
                '规则检查'))
    return issues


def check_script_bindings(ontology_dir: Path, all_docs: dict) -> list:
    """头部「关联operation」决定脚本能否作为独立脚本导出（与后端知识包导出同一口径）。

    写了名字但对应 operation 不存在：脚本只剩源码文件，modeling 与 consumer 都执行不到它 → 错误。
    写「无」：只能作为被其他脚本 import 的辅助模块 → 建议，确认不是漏绑。_ 开头的辅助模块不查。
    """
    scripts_dir = ontology_dir / 'scripts'
    if not scripts_dir.is_dir():
        return []
    operations = {doc.path.stem for doc in all_docs.values() if doc.doc_type == 'operation'}
    issues = []
    for path in sorted(scripts_dir.glob('*.py')):
        if path.name.startswith('_'):
            continue
        rel = path.relative_to(ontology_dir).as_posix()
        try:
            bound = script_bound_operation(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError):
            continue
        if not bound:
            issues.append(Issue(
                rel, '建议', '脚本绑定',
                '头部「关联operation」为「无」：该脚本不会作为独立脚本导出，modeling 与 consumer 都不会单独执行它，'
                '只能被其他脚本 import 复用。若它需要被执行，填上调用它的 operation 名',
                '规则检查'))
        elif bound not in operations:
            issues.append(Issue(
                rel, '错误', '脚本绑定',
                f'头部「关联operation」写的「{bound}」在 ontology/operation/ 下没有对应文档：该脚本不会作为'
                '独立脚本导出，modeling 与 consumer 都执行不到它。改成已存在的 operation 文件名（不带 .md）',
                '规则检查'))
    return issues



# =============================================================================
# REPORT GENERATOR
# =============================================================================

SEVERITY_ICON = {'错误': '❌', '警告': '⚠️', '建议': '💡'}


def generate_report(issues: list, ontology_dir: str) -> str:
    now = datetime.now(REPORT_TZ).strftime('%Y-%m-%d %H:%M:%S')

    def cnt(lst, sev): return sum(1 for i in lst if i.severity == sev)

    lines = [
        '# Ontology 检查报告', '',
        f'生成时间：{now} Asia/Shanghai',
        f'检查目录：{ontology_dir}',
        f'规则检查：✓  |  语义检查：由 Claude 执行（semantic-check-agent）',
        '', '---', '',
        '## 汇总', '',
        '| 类型 | 错误 | 警告 | 建议 |',
        '|------|------|------|------|',
        f'| 规则检查 | {cnt(issues,"错误")} | {cnt(issues,"警告")} | {cnt(issues,"建议")} |',
        '', '---', '',
    ]

    def render(section_issues: list, title: str):
        lines.append(f'## {title}')
        lines.append('')
        if not section_issues:
            lines.append('无问题。')
            lines.append('')
            return
        by_file: dict = {}
        for issue in section_issues:
            by_file.setdefault(issue.file, []).append(issue)
        for fname, file_issues in sorted(by_file.items()):
            lines.append(f'### {fname}')
            lines.append('')
            for issue in file_issues:
                icon = SEVERITY_ICON.get(issue.severity, '•')
                lines.append(f'- {icon} **[{issue.severity}][{issue.category}]** {issue.message}')
            lines.append('')

    render(issues, '规则检查结果')
    return '\n'.join(lines)


# =============================================================================
# CLI
# =============================================================================

def check_industry_rules(ontology_dir: Path, all_docs: dict, check_docs: dict) -> list:
    """已启用行业包的声明式规则（详设 5.5；规则文件由装配器放在 .claude/industry/<包>/），只给警告或建议。"""
    rules = industry_rules.load(Path(ontology_dir).parent)
    if not rules:
        return []
    issues = []
    for doc in check_docs.values():
        fields = {str(row.get(column, '')).strip() for row in doc.attribute_rows for column in ('中文名称', '英文名称')}
        targets = {target for *_, target, _note in _object_relations(doc, all_docs)} if doc.doc_type == 'object' else set()
        for info, concepts, rule in rules:
            problems = industry_rules.violations(doc.doc_type, doc.path.stem, doc.sections, fields - {''}, targets,
                                                 doc.raw, concepts, rule)
            if problems:
                source = f"{info.get('label') or info.get('name')} {rule.get('id') or ''}".strip()
                issues.append(Issue(_rel(doc), industry_rules.level(rule), '行业规则',
                                    f"{rule.get('title') or rule.get('id')}（{source}）：{'；'.join(problems)}。"
                                    f"{rule.get('message') or ''}", '规则检查'))
    return issues


def run_checks(ontology_dir: Path, target_files: list = None, include_mock: bool = False,
               include_knowledge: bool = False, include_scripts: bool = False,
               tables: dict = None, strict_targets: bool = False, profiles: dict = None,
               schema_mode: dict = None) -> list:
    """profiles：{表名: 取值画像}，属性类型按它核对。tables 与 profiles 都不传时从工作区读取；
    只传 tables 时没有取值证据，类型只查写法、取值核对记为未验证。schema_mode 是项目的对象来源
    （schema_reconcile.project_mode）；不传时按 ontology 所在的工作区读，在临时副本里检查时由调用方传入。"""
    print(f"Loading ontology from {ontology_dir}...", file=sys.stderr)
    all_docs = load_ontology(ontology_dir)
    print(f"  {len(all_docs)} documents loaded", file=sys.stderr)

    # Determine which docs to check
    if target_files:
        check_docs = {k: v for k, v in all_docs.items() if k in target_files}
        skipped = [f for f in target_files if f not in all_docs]
        if skipped:
            if strict_targets:
                raise ValueError('指定产物未被检查器加载，不能按通过处理')
            print(f"  WARNING: stems not found: {skipped}", file=sys.stderr)
        print(f"  Incremental mode: checking {len(check_docs)} of {len(all_docs)} docs", file=sys.stderr)
    else:
        check_docs = all_docs

    issues = list(check_duplicate_stems(ontology_dir))
    issues += check_file_locations(ontology_dir)
    issues += check_unpackaged_knowledge(ontology_dir)
    issues += check_solver_bindings(ontology_dir)
    term_map = build_term_map(all_docs)
    missing_text = []
    if tables is None:
        tables = load_table_headers(ontology_dir)
        profiles = load_table_profiles(ontology_dir) if profiles is None else profiles
        missing_text = _missing_text_versions(ontology_dir.resolve().parent)
    elif profiles is None:
        profiles = {}
    report_categories = load_report_categories(ontology_dir)
    mode = schema_mode or schema_reconcile.project_mode(ontology_dir.resolve().parent)
    field_index = joins = None  # 只有操作 / 规则用到，按需建一次

    print("Running rule checks...", file=sys.stderr)
    for doc in check_docs.values():
        issues += check_todo_placeholders(doc)
        issues += check_entity_keys(doc)
        issues += check_report_source_anchors(doc, Path(ontology_dir).resolve().parent)
        if doc.doc_type in ('operation', 'rule'):
            if field_index is None:
                field_index, joins = _field_index(all_docs, tables), declared_joins(all_docs, tables)
            issues += check_field_equivalence(doc, field_index, joins)
        if doc.doc_type == 'object':
            issues += check_object_structure(doc)
            issues += check_object_data_source(doc)
            issues += check_object_columns(doc, tables, missing_text)
            issues += check_object_source_candidates(doc, tables)
            issues += check_object_table(doc)
            issues += check_object_field_name_conflicts(doc)
            issues += check_object_field_keys(doc)
            issues += check_object_primary_key(doc)
            issues += check_object_links(doc, all_docs)
            issues += check_object_relation_joins(doc, all_docs, tables)
            issues += check_object_duplicate_relations(doc, all_docs, tables)
            issues += check_object_relation_names(doc)
            issues += check_object_self_relations(doc, tables)
            issues += check_graph_identifiers(doc, tables)
            issues += check_derived_attribute_markers(doc, all_docs)
            issues += check_derived_tags(doc, all_docs, mode)
            issues += check_object_types(doc, tables, profiles)
        elif doc.doc_type == 'operation':
            issues += check_entity_placement(doc, report_categories)
            issues += check_operation_structure(doc)
            issues += check_operation_table(doc)
            issues += check_operation_links(doc, all_docs)
            issues += check_operation_sub_refs(doc, all_docs)
            issues += check_operation_caller_refs(doc, all_docs)
            issues += check_operation_standalone(doc, all_docs)
            issues += check_operation_flow_refs(doc, all_docs)
            issues += check_terminology(doc, term_map)
            issues += check_branch_completeness(doc)
            issues += check_sub_operation_contract(doc, all_docs)
        elif doc.doc_type == 'rule':
            issues += check_entity_structure(doc, RULE_REQUIRED_SECTIONS, '规则')
            issues += check_entity_links(doc, all_docs, '规则')
        elif doc.doc_type == 'metric':
            issues += check_entity_structure(doc, METRIC_REQUIRED_SECTIONS, '指标')
            issues += check_entity_links(doc, all_docs, '指标')
        elif doc.doc_type == 'action':
            issues += check_action_structure(doc)
            issues += check_action_orphan(doc, all_docs)

    issues += check_relation_join_conflicts(all_docs, tables, check_docs)
    issues += check_intermediate_objects(all_docs, check_docs, tables, missing_text, mode)
    issues += check_schema_correspondence(ontology_dir, check_docs, tables, missing_text, mode)
    issues += check_package_limits(all_docs, check_docs)
    issues += check_industry_rules(ontology_dir, all_docs, check_docs)

    if include_mock:
        mock_dir = ontology_dir / 'data-mock'
        mock_issues = check_mock_data(all_docs, mock_dir)
        print(f"  Mock-data checks done: {len(mock_issues)} issues", file=sys.stderr)
        issues += mock_issues

    if include_knowledge:
        knowledge_issues = check_knowledge(ontology_dir)
        print(f"  Knowledge checks done: {len(knowledge_issues)} issues", file=sys.stderr)
        issues += knowledge_issues

    if include_scripts:
        issues += check_scripts(ontology_dir)
        issues += check_script_safety(ontology_dir)
        issues += check_script_bindings(ontology_dir, all_docs)

    print(f"  Rule checks done: {len(issues)} issues", file=sys.stderr)

    return issues


def main():
    parser = argparse.ArgumentParser(
        description='Check business knowledge ontology docs for quality issues.'
    )
    parser.add_argument('ontology_dir', help='Ontology root directory (contains object/, operation/, action/)')
    parser.add_argument('--output', default=None,
                        help='Report output path (default: tmp/ontology-check/report_YYYYMMDD_HHMMSS.md, not versioned)')
    parser.add_argument('--json', action='store_true', help='Output issues as JSON array to stdout, skip file report')
    parser.add_argument('--files', nargs='*', default=None,
                        help='Only check these file stems (e.g. 订单 创建订单). Loads all docs for cross-ref.')
    parser.add_argument('--include-mock', action='store_true',
                        help='Also check ontology/data-mock/ for primary-key uniqueness and foreign-key integrity')
    parser.add_argument('--include-knowledge', action='store_true',
                        help='Also validate ontology/knowledge/ entries')
    parser.add_argument('--include-scripts', action='store_true',
                        help='Validate ontology/scripts Python syntax and argparse contracts')
    args = parser.parse_args()

    ontology_dir = Path(args.ontology_dir)
    if not ontology_dir.exists():
        print(f"Error: not found: {ontology_dir}", file=sys.stderr)
        sys.exit(1)

    issues = run_checks(ontology_dir, target_files=args.files, include_mock=args.include_mock,
                        include_knowledge=args.include_knowledge, include_scripts=args.include_scripts)

    if args.json:
        print(json.dumps(
            [{"severity": i.severity, "category": i.category, "file": i.file, "message": i.message} for i in issues],
            ensure_ascii=False
        ))
        return

    # 默认写进不进版本的 tmp/：写在工作区根目录会被下一次 `git add -A` 带进提交
    output_path = args.output or f"tmp/ontology-check/report_{datetime.now(REPORT_TZ).strftime('%Y%m%d_%H%M%S')}.md"
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_text(generate_report(issues, str(ontology_dir)), encoding='utf-8')

    rule_errors = sum(1 for i in issues if i.severity == '错误')
    print(f"\nReport saved to: {output_path}", file=sys.stderr)
    print(f"Total: {len(issues)} issues ({rule_errors} errors)", file=sys.stderr)


if __name__ == '__main__':
    main()
