#!/usr/bin/env python3
"""
决定清单 —— 建模中要用户做的业务判断：先登记、再问；答了的随消息带给助手，落实后标记（ADR-0113）。

清单就是建模蓝图 `research/blueprint.json` 的 `questions[]`（蓝图不进上游指纹，改它不让提取过期）。登记来的问题
比资料分析写的多几样字段（都可选，老蓝图照读）：

    target       落点 {kind: object|attribute|operation|rule|metric|item|scope, name, attribute?}
    category     含义 | 范围 | 冲突 | 取舍
    options[]    {id, label, effect}：effect 是选它会怎么改知识包
    recommended  推荐项的选项 id；confidence 推荐项的把握（0～1）；conservative 最稳妥的选项 id（可选，自主构建
                 把握不够时选它）；sources 出处（不给用户看）
    origin       哪一步登记的（界面上的步骤名）
    answer       {option_id?, custom_text?, by: user|auto, at}；applied 答案已落到文档里；assumption 没问、按推荐项记的

登记号「决定 N」对应问题编号 qN。目标问题（kind=goal）只由资料分析写进蓝图草稿，不走登记。

只用标准库，不调用模型。由 blueprint.py 的同名子命令转过来：

    ask <草稿.json>        登记要问的问题，每题一行：ok / pending / decided / error（见 ask 的说明）
    assume <草稿.json>     不问，按推荐项记成假设
    applied <决定N>…       这几个决定已经落到文档里
    decisions [--unapplied]  列出已答的决定（--unapplied 只列还没落实的）
    reply <草稿.json>      核对原题后写入用户明确给出的答复
"""

from __future__ import annotations

import contextlib
import copy
import json
import re
from pathlib import Path

import blueprint
import onto_metamodel

CATEGORIES = ('含义', '范围', '冲突', '取舍')
TARGET_KINDS = ('object', 'attribute', 'operation', 'rule', 'metric', 'item', 'scope')
_ENTRY_KINDS = ('object', 'operation', 'rule', 'metric')
_TARGET_LABELS = {'object': '对象', 'operation': '操作', 'rule': '规则', 'metric': '指标'}
TITLE_MAX = 200
BACKGROUND_MAX = 400
LABEL_MAX = 60
EFFECT_MAX = 200
OPTIONS_MAX = 6
LINE_MAX = 30  # 注入给助手的已定决定最多几条
RECOMMENDED_TAG = '（推荐）'
CONSERVATIVE_TAG = '（保守）'
LOCK_REL = Path('.ontology-state') / 'blueprint.lock'
CHAT_CHOICE_ONLY = True  # 宿主据此区分会把编号后的任意文字当成答复的旧脚本
_TICKET_RE = re.compile(r'决定\s*(\d{1,4})')
_TAG_RE = re.compile(r'\s*[（(](?:推荐|保守)[)）]\s*$')

# 给用户看的文字里不该出现的内部写法（交互规范「技术术语不外泄」「请专家确认卡类」第 3 条）
_PATH_RE = re.compile(r'(?:\.claude|\.ontology-state|resource|research|ontology|reports)/|'
                      r'\.(?:md|json|py|yaml|drawio|xlsx|docx|csv)\b', re.IGNORECASE)
_INTERNAL_ID_RE = re.compile(r'\b(?:ITEM|OBJ|OP|OPS|RULE|MET|ISSUE|GAP)-?\d+\b')
_SNAKE_RE = re.compile(r'\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b')
_CAMEL_RE = re.compile(r'\b[a-z]+[A-Z][A-Za-z0-9]*\b')
_WORD_RE = re.compile(r'(?<![A-Za-z])[A-Za-z]{2,}(?![A-Za-z])')
# 只认内部用的英文词：业务里常见的英文（PDF、Excel、SKU、app、数据 Schema）不算。历史决策卡试跑里命中的都在这里
TECH_WORDS = frozenset((
    'resource', 'research', 'ontology', 'reports', 'report', 'object', 'objects', 'operation', 'operations', 'rule',
    'rules', 'metric', 'metrics', 'flowchart', 'semantic', 'json', 'yaml', 'xlsx', 'docx', 'csv', 'md', 'drawio',
    'mock', 'testcase', 'diff', 'commit', 'todo', 'true', 'false', 'null', 'none', 'purpose', 'agent', 'hook',
    'prompt', 'sheet', 'text', 'all'))
_LINK_RE = re.compile(r'\[\[|\]\]')
# 检查报告里的问题类别名：照搬给用户就是「问了用户答不了的」。只放业务里不会这么说的；方括号标签（[未完成项]）另认
CHECK_NAMES = ('参数未使用', '关联不合理', '逻辑缺陷', '类型待确认', '类型冲突', '类型非法', '字段引用', '输出可推导',
               '覆盖缺口', '语义检查')
# 处理方式不是业务判断：选项只是这些词的，问的是平台机制（确认提交、增量还是重做、处理哪些），不该问
MECHANISM_LABELS = frozenset(('确认', '确认提交', '确认修改', '需要修改', '需要调整', '取消', '跳过', '增量', '重做',
                              '继续', '完成', '全部', '高置信', '我来提供方案'))
_TAG_LABEL_RE = re.compile(r'(?<!\[)\[[^\[\]\n]{2,8}\](?!\])|【[^】\n]{2,8}】')


class DecisionError(ValueError):
    pass


# ---------------------------------------------------------------------------
# 登记号与文字
# ---------------------------------------------------------------------------


def ticket(question_id: str) -> str:
    """qN → 「决定 N」。"""
    return f"决定 {str(question_id).lstrip('q')}"


def ticket_of(text) -> str | None:
    """卡片小标题、命令参数里的「决定 N」→ qN；没有时 None。"""
    found = _TICKET_RE.search(str(text or ''))
    return f'q{int(found.group(1))}' if found else None


def plain_label(label) -> str:
    return _TAG_RE.sub('', str(label or '')).strip()


def user_text_problems(text) -> list:
    """给用户看的一段文字里的内部写法；没有时空列表。"""
    text = str(text or '')
    problems = []
    if _PATH_RE.search(text):
        problems.append('有文件位置')
    if _INTERNAL_ID_RE.search(text):
        problems.append('有内部编号')
    if _LINK_RE.search(text):
        problems.append('有链接写法')
    if any(name in text for name in CHECK_NAMES) or _TAG_LABEL_RE.search(text):
        problems.append('有检查项名称')
    if _SNAKE_RE.search(text) or _CAMEL_RE.search(text) or any(
            word.lower() in TECH_WORDS for word in _WORD_RE.findall(text)):
        problems.append('有英文字段名')
    return problems


def target_label(target: dict | None) -> str:
    """落点的业务说法：「门店 · 月销售额」「建模范围」。"""
    target = target or {}
    if target.get('kind') == 'scope':
        return target.get('name') or '建模范围'
    name = str(target.get('name') or '')
    return f"{name} · {target['attribute']}" if target.get('attribute') else name


def answer_text(question: dict) -> str:
    answer = question.get('answer') or {}
    if answer.get('custom_text'):
        return str(answer['custom_text'])
    option = next((item for item in question.get('options') or [] if item.get('id') == answer.get('option_id')), None)
    return option['label'] if option else ''


# ---------------------------------------------------------------------------
# 落点存在吗
# ---------------------------------------------------------------------------


def _entry_path(root: Path, kind: str, name: str) -> Path | None:
    entity = onto_metamodel.BY_KIND.get(kind)
    if entity is None:
        return None
    stem = onto_metamodel.encode_filename(name)
    for directory in entity.directories:
        path = Path(root) / directory / f'{stem}{entity.suffix}'
        if path.is_file():
            return path
    return None


def _has_attribute(path: Path, attribute: str) -> bool:
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return False
    rows = onto_metamodel.parse_document('object', text)['rows']
    for table in rows.values():
        for row in table.values():
            names = {onto_metamodel.strip_links(str(row.get(column) or ''), use_alias=False).strip()
                     for column in ('中文名称', '英文名称')}
            if attribute in names:
                return True
    return False


def _known_item(root: Path, name: str) -> bool:
    """还没建成条目的业务名：资料分析报告里写过，或是数据表的表名（提取对象整理出的表头清单）。"""
    headers = Path(root) / '.ontology-state' / 'table-headers.json'
    try:
        if name in headers.read_text(encoding='utf-8'):
            return True
    except OSError:
        pass
    directory = Path(root) / 'research'
    if not directory.is_dir():
        return False
    for path in directory.rglob('*.md'):
        try:
            if name in path.read_text(encoding='utf-8'):
                return True
        except OSError:
            continue
    return False


def target_problem(root: Path, target) -> str:
    """落点不合法或找不到时的原因；没问题时空串。"""
    if not isinstance(target, dict):
        return '要写落点（这个回答会改哪个对象、属性、操作、规则或指标）'
    kind, name = target.get('kind'), str(target.get('name') or '').strip()
    if kind not in TARGET_KINDS:
        return f"落点类型只能是 {'、'.join(TARGET_KINDS)}"
    if kind == 'scope':
        return ''
    if not name:
        return '落点要写名称'
    if kind == 'item':
        return '' if _known_item(root, name) else f'资料分析报告和数据表里都找不到「{name}」'
    if kind == 'attribute':
        attribute = str(target.get('attribute') or '').strip()
        if not attribute:
            return '属性落点要写属性名'
        path = _entry_path(root, 'object', name)
        if path is None:
            return f'找不到对象「{name}」'
        return '' if _has_attribute(path, attribute) else f'对象「{name}」里没有属性「{attribute}」'
    return '' if _entry_path(root, kind, name) else f"找不到{_TARGET_LABELS[kind]}「{name}」"


# ---------------------------------------------------------------------------
# 草稿 → 问题
# ---------------------------------------------------------------------------


def _target(raw: dict) -> dict:
    target = {'kind': raw.get('kind'), 'name': str(raw.get('name') or '').strip()[:blueprint.NAME_MAX * 2]}
    if raw.get('attribute'):
        target['attribute'] = str(raw['attribute']).strip()[:blueprint.NAME_MAX * 2]
    return target


def normalize(root: Path, item) -> tuple[dict | None, str]:
    """草稿里的一题 → (问题, '')；不合格时 (None, 原因)。问题还没有编号。"""
    if not isinstance(item, dict):
        return None, '每一题要是一个对象'
    title = str(item.get('title') or '').strip()
    background = str(item.get('background') or '').strip()
    if not title:
        return None, '要写问题'
    if len(title) > TITLE_MAX or len(background) > BACKGROUND_MAX:
        return None, f'问题不超过 {TITLE_MAX} 字，背景不超过 {BACKGROUND_MAX} 字'
    if not background:
        return None, '背景要写一句：资料为什么答不了'
    problem = target_problem(root, item.get('target'))
    if problem:
        return None, problem
    category = item.get('category')
    if category not in CATEGORIES:
        return None, f"类型只能是 {'、'.join(CATEGORIES)}"
    sources = [str(value).strip()[:400] for value in item.get('sources') or [] if str(value).strip()][:20]
    if category == '冲突' and len(sources) < 2:
        return None, '冲突类要写至少两处出处'
    raw_options = [option for option in item.get('options') or [] if isinstance(option, dict)]
    if len(raw_options) < 2 or len(raw_options) > OPTIONS_MAX:
        return None, f'选项要 2～{OPTIONS_MAX} 个'
    options, labels = [], []
    for raw in raw_options:
        label, effect = plain_label(raw.get('label'))[:LABEL_MAX], str(raw.get('effect') or '').strip()[:EFFECT_MAX]
        if not label:
            return None, '每个选项要有名字'
        if not effect:
            return None, f'选项「{label}」没写对知识包的改动'
        if label in labels:
            return None, f'选项「{label}」重复'
        if label in MECHANISM_LABELS:
            return None, f'选项「{label}」是处理方式，不是业务判断：这类事自己定，不问'
        labels.append(label)
        options.append({'label': label, 'effect': effect})
    recommended = plain_label(item.get('recommended'))
    if recommended not in labels:
        return None, '推荐项要是其中一个选项的名字'
    conservative = plain_label(item.get('conservative'))
    if conservative and (conservative not in labels or conservative == recommended):
        return None, '最稳妥的选项要是推荐项以外的一个选项'
    try:
        confidence = float(item.get('confidence'))
    except (TypeError, ValueError):
        return None, '要写推荐项的把握（0～1）'
    if not 0 <= confidence <= 1:
        return None, '把握要在 0～1 之间'
    texts = [title, background] + [part for option in options for part in (option['label'], option['effect'])]
    found = sorted({problem for text in texts for problem in user_text_problems(text)})
    if found:
        return None, f"给用户看的文字{'、'.join(found)}，改成业务说法（出处写在 sources 里）"
    # 推荐项排第一（确认卡、自主构建都按这个顺序认推荐）
    options.sort(key=lambda option: option['label'] != recommended)
    for index, option in enumerate(options):
        option['id'] = blueprint._option_id(index)
    question = {'title': title, 'background': background, 'target': _target(item['target']), 'category': category,
                'options': options, 'recommended': options[0]['id'], 'confidence': round(confidence, 2),
                'sources': sources, 'answer': None, 'applied': False}
    if conservative:
        question['conservative'] = next(option['id'] for option in options if option['label'] == conservative)
    return question, ''


def find_same(doc: dict, question: dict) -> dict | None:
    """同一落点和依据下，优先匹配原题。分类变化不重复问，选项含义变化不能复用。"""
    key = blueprint.decision_key(question)
    matches = []
    for item in doc.get('questions') or []:
        if item.get('target') and not item.get('same_as') and blueprint.decision_key(item) == key:
            matches.append(item)
    exact = [item for item in matches if item.get('title') == question.get('title')]
    if exact:
        answers = {answer_text(item) for item in exact if item.get('answer')}
        if len(answers) > 1:
            raise DecisionError('同一问题已有不同答复，请先在建模蓝图中核对')
        return next((item for item in exact if item.get('answer')), exact[0])
    # 同一条目只改了问法时沿用登记，未指定对象的范围题必须题目一致。
    same = [item for item in matches if item.get('category') == question.get('category')]
    return same[0] if key[1] and len(same) == 1 else None


def card(question: dict) -> dict:
    """AskUserQuestion 的一题：推荐项排第一、label 带「（推荐）」，最稳妥的带「（保守）」，小标题写登记号。"""
    def tagged(option: dict) -> str:
        if option['id'] == question.get('recommended'):
            return option['label'] + RECOMMENDED_TAG
        return option['label'] + (CONSERVATIVE_TAG if option['id'] == question.get('conservative') else '')

    options = [{'label': tagged(option), 'description': option.get('effect') or ''}
               for option in question.get('options') or []]
    return {'question': question['title'], 'header': ticket(question['id']), 'options': options, 'multiSelect': False}


# ---------------------------------------------------------------------------
# 读写（加锁：助手登记、平台写回答可能同时发生）
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _locked(root: Path):
    lock = Path(root) / LOCK_REL
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # 非 POSIX：不加锁
        yield
        return
    with open(lock, 'a+', encoding='utf-8') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def update(root: Path, change) -> object:
    """读蓝图 → change(doc) → 写回；没有蓝图时从只有一段「全部」的空蓝图开始。返回 change 的返回值。"""
    with _locked(root):
        doc = blueprint.load(root) or blueprint.full()
        before = copy.deepcopy(doc)
        result = change(doc)
        if doc != before:
            doc['updated_at'] = blueprint._now()
            blueprint.save(root, doc)
        return result


def _now() -> str:
    return blueprint._now()


def register(root: Path, draft: dict, *, assume: bool = False) -> tuple[list, bool]:
    """登记一份草稿：返回 ([(状态, 登记号或第几题, 内容)], 有没有不合格的)。状态 ok / pending / decided / error。"""
    if not isinstance(draft, dict) or not isinstance(draft.get('questions'), list) or not draft['questions']:
        raise DecisionError('草稿要有 questions 列表')
    origin = str(draft.get('origin') or '').strip()[:blueprint.NAME_MAX]

    def change(doc: dict) -> list:
        results = []
        for number, item in enumerate(draft['questions'], 1):
            question, problem = normalize(root, item)
            if question is None:
                results.append(('error', f'第{number}题', problem))
                continue
            same = find_same(doc, question)
            if same is not None and same.get('answer'):
                results.append(('decided', ticket(same['id']), answer_text(same)))
                continue
            if same is not None and not assume:
                results.append(('pending', ticket(same['id']), card(same)))
                continue
            if same is None:
                question['id'] = f"q{blueprint._next(doc, 'question')}"
                question['origin'] = origin
                doc.setdefault('questions', []).append(question)
                same = question
                blueprint.sync_terms(doc)
                if same.get('answer'):
                    results.append(('decided', ticket(same['id']), answer_text(same)))
                    continue
            if assume:
                same['answer'] = {'option_id': same['recommended'], 'by': 'auto', 'at': _now()}
                same['assumption'] = True
                results.append(('ok', ticket(same['id']), answer_text(same)))
            else:
                results.append(('ok', ticket(same['id']), card(same)))
        return results

    results = update(root, change)
    return results, any(status == 'error' for status, _, _ in results)


def record_answer(root: Path, question_id: str, *, label: str = '', custom_text: str = '', by: str = 'user') -> bool:
    """写回一题的回答（平台在用户答卡、自主构建代答后调）：label 对上选项记选项，否则记成用户的说法。
    不覆盖已有人工回答。用户复核、改判可以替换自动假设。"""
    label, custom_text = plain_label(label), str(custom_text or '').strip()[:500]

    def change(doc: dict) -> bool:
        question = next((item for item in doc.get('questions') or [] if item.get('id') == question_id), None)
        if question is None or question.get('kind') == blueprint.GOAL_KIND:
            return False
        previous = question.get('answer')
        if previous and not (previous.get('by') == 'auto' and by == 'user'):
            return False
        option = next((item for item in question.get('options') or [] if item.get('label') == label), None)
        if option is not None:
            answer = {'option_id': option['id']}
        elif label or custom_text:
            answer = {'custom_text': custom_text or label}
        else:
            return False
        if previous and answer_text(question) != (label or custom_text):
            question['applied'] = False
        question.pop('assumption', None)
        question['answer'] = {**answer, 'by': by if by in ('user', 'auto') else 'user', 'at': _now()}
        blueprint.sync_terms(doc, question_ids={question_id})
        return True

    return bool(update(root, change))


def chat_edit(doc: dict, text: str) -> dict | None:
    """编号只用于定位问题。聊天自动写回须唯一匹配未答项的选项或候选叫法。"""
    text = text.strip()
    if not text or len(text) > 520 or '\n' in text:
        return None
    if text.endswith(('?', '？')):
        return None
    naming = re.fullmatch(r'(?:统一叫|统一称为|统一用|统一命名为)[：: ]*(.+?)。?', text)
    if naming:
        chosen = naming[1].strip(' 「」“”')
        terms = (doc.get('terms') or {}).get('ambiguous') or []
        matches = [t for t in terms if chosen in t['variants']]
        if len(matches) == 1 and not matches[0].get('chosen'):
            return {'mode': 'draft', 'term_choices': [{'term_id': matches[0]['id'], 'chosen': chosen}]}
        return None
    explicit = re.fullmatch(r'决定\s*([1-9]\d*)\s*[:：]\s*(.+?)。?', text)
    selection = re.fullmatch(r'(?:我选择|我选|选择|选)\s*(.+?)。?', text)
    if not explicit and not selection:
        return None
    reply = (explicit[2] if explicit else selection[1]).strip()
    if not reply or len(reply) > 500 or reply in ('关闭', '请关闭', '已回答', '已处理', '继续'):
        return None
    matches = []
    for question in doc.get('questions') or []:
        if explicit and question['id'] != 'q' + explicit[1]:
            continue
        options = [o for o in question.get('options') or [] if o['label'] == reply]
        if question.get('kind') == blueprint.GOAL_KIND or question.get('answer'):
            if options:
                return None
            continue
        if len(options) > 1:
            return None
        if options:
            matches.append({'question_id': question['id'], 'option_id': options[0]['id']})
    return {'mode': 'draft', 'answers': matches} if len(matches) == 1 else None


def record_chat_reply(root: Path, text: str) -> bool:
    def change(doc: dict) -> bool:
        edit = chat_edit(doc, text)
        if edit is None:
            return False
        doc.update(blueprint.apply_edit(doc, edit))
        return True

    return bool(update(root, change))


def reply_hint(doc: dict | None) -> str:
    """提供未答问题的编号与叫法，普通说明不自动当成用户决定。"""
    pending = [q for q in (doc or {}).get('questions') or [] if not q.get('answer') and q.get('kind') != 'goal']
    terms = [t for t in ((doc or {}).get('terms') or {}).get('ambiguous') or [] if not t.get('chosen')]
    if not pending and not terms:
        return ''
    lines = ['蓝图中尚未解决的事项（不要重复提问）。仅当用户本次明确回答了具体问题或选定了叫法时，'
             '用 blueprint.py reply <草稿.json> 写回。不要把询问、猜测或单纯要求关闭当作答案。']
    for q in pending[:LINE_MAX]:
        lines.append(f"- {q['id']} {q['title']}")
    for term in terms[:LINE_MAX]:
        lines.append(f"- {term['id']} {' / '.join(term['variants'])}")
    return '\n'.join(lines)


def reply(root: Path, draft: dict) -> list[str]:
    """对话中的业务补充按原题写回，不能替用户确认目标或覆盖已有答复。"""
    if not isinstance(draft, dict) or not all(isinstance(draft.get(k, []), list) for k in ('answers', 'term_choices')):
        raise DecisionError('请提供蓝图回答')
    def change(doc: dict) -> list[str]:
        questions = {q['id']: q for q in doc.get('questions', [])}
        terms = {t['id']: t for t in doc.get('terms', {}).get('ambiguous', [])}
        edit = {'mode': 'draft', 'term_choices': [], 'answers': []}
        changed = []
        for answer in draft.get('answers') or []:
            q = questions.get(answer.get('question_id')) if isinstance(answer, dict) else None
            if not q or q.get('title') != answer.get('title'):
                raise DecisionError('请核对原问题和编号')
            if q.get('kind') == 'goal' or q.get('answer'):
                raise DecisionError('请核对原问题、编号和回答状态，目标问题请在蓝图中回答')
            value = answer.get('custom_text')
            if not isinstance(value, str) or not value.strip() or len(value) > 500:
                raise DecisionError('请填写用户原答复，最多 500 字')
            if value.rstrip().endswith(('?', '？')):
                raise DecisionError('不能将追问写入蓝图，请等待用户明确作答')
            edit['answers'].append({'question_id': q['id'], 'custom_text': value})
            changed.append(q['id'])
        for choice in draft.get('term_choices') or []:
            term = terms.get(choice.get('term_id')) if isinstance(choice, dict) else None
            if not term or term.get('chosen') or choice.get('chosen') not in term['variants']:
                raise DecisionError('请核对术语编号、叫法和统一状态')
            edit['term_choices'].append(choice)
            changed.append(term['id'])
        if not changed or len(set(changed)) != len(changed):
            raise DecisionError('请逐项提交答复，不可为空或重复')
        doc.update(blueprint.apply_edit(doc, edit))
        return changed

    return update(root, change)


def mark_applied(root: Path, tickets: list) -> tuple[list, list]:
    """标记落实：返回 (标好的登记号, 不存在或还没答的登记号)。"""
    wanted = [(raw, ticket_of(raw) or (raw if str(raw).startswith('q') else None)) for raw in tickets]

    def change(doc: dict) -> tuple[list, list]:
        by_id = {item.get('id'): item for item in doc.get('questions') or []}
        done, missing = [], []
        for raw, question_id in wanted:
            question = by_id.get(question_id)
            if question is None or not question.get('answer'):
                missing.append(str(raw))
                continue
            question['applied'] = True
            done.append(ticket(question_id))
        return done, missing

    return update(root, change)


# ---------------------------------------------------------------------------
# 读给助手
# ---------------------------------------------------------------------------


def decided(doc: dict | None, *, unapplied: bool = False) -> list:
    """已答的决定（目标问题除外，目标的回答已改进项目目标）。"""
    out = []
    for question in (doc or {}).get('questions') or []:
        if question.get('kind') == blueprint.GOAL_KIND or not question.get('answer') or question.get('same_as'):
            continue
        if unapplied and question.get('applied'):
            continue
        out.append(question)
    return out


def line_of(question: dict) -> str:
    where = target_label(question.get('target')) or question.get('title') or ''
    note = '（假设）' if question.get('assumption') or (question.get('answer') or {}).get('by') == 'auto' else ''
    return f"{ticket(question['id'])}｜{where}｜{answer_text(question)}{note}"


def decisions_line(doc: dict | None) -> str:
    """注入给助手的一段：已定的决定照着建、不再问；答了还没落实的要落实。没有时空串。"""
    items = decided(doc)
    if not items:
        return ''
    lines = ['已定的决定（照着建，不再问；条目命名和正文照用）：']
    lines += [f'- {line_of(item)}' for item in items[-LINE_MAX:]]
    pending = [ticket(item['id']) for item in items if not item.get('applied')]
    if pending:
        lines.append(f"还没落到文档里：{'、'.join(pending[-LINE_MAX:])}。改好对应的文档后运行 "
                     f"`python3 .claude/scripts/blueprint.py applied {' '.join(pending[-LINE_MAX:])}`（只写真改了的）。")
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# 命令行（blueprint.py 转过来）
# ---------------------------------------------------------------------------


def _read_draft(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise DecisionError(f'草稿读不出来：{exc}') from exc


def main(command: str, args: list, root: Path, say) -> int:
    """ask / assume 的退出码：0 没有不合格的；1 有；2 检查不了。applied 有对不上的登记号时 1。"""
    try:
        if command == 'reply':
            if len(args) != 1:
                raise DecisionError('用法：blueprint.py reply <草稿.json>')
            written = reply(root, _read_draft(args[0]))
            say('ok:' + '、'.join(written))
            return 0
        if command in ('ask', 'assume'):
            if not args:
                say(f'error:用法：blueprint.py {command} <草稿.json>', error=True)
                return 2
            results, failed = register(root, _read_draft(args[0]), assume=command == 'assume')
            for status, label, content in results:
                if isinstance(content, dict):
                    content = json.dumps(content, ensure_ascii=False)
                say(f"{status}:{label.replace(' ', '')}:{content}")
            return 1 if failed else 0
        if command == 'applied':
            if not args:
                say('error:用法：blueprint.py applied <决定N>…', error=True)
                return 1
            done, missing = mark_applied(root, args)
            for label in done:
                say(f"ok:{label.replace(' ', '')}")
            for label in missing:
                say(f'error:{label}:不存在或还没回答')
            return 1 if missing else 0
        if command == 'decisions':
            for question in decided(blueprint.load(root), unapplied='--unapplied' in args):
                say(line_of(question).replace(' ', '', 1))
            return 0
    except (DecisionError, blueprint.BlueprintError) as exc:
        say(f'error:{exc}', error=True)
        return 2
    except OSError as exc:
        say(f'error:{exc}', error=True)
        return 2
    say(f'error:未知子命令 {command}', error=True)
    return 2
