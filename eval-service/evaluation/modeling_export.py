"""The report, answers and suggestions as modeling receives them.

Modeling revises the package from what fails; it never needs the reference answers of questions that already pass,
and a judge reason often restates the reference values. So the modeling copies leave out passed cases, hide the
numbers of judge reasons, and drop agent-execution findings, which are not the package's to fix. Case numbers and
result IDs stay those of the full report, which /ontology-evolution relies on.
"""
import json
import re

NAMES = {'report.md': 'report.modeling.md', 'answers.json': 'answers.modeling.json',
         'suggestions.md': 'suggestions.modeling.md'}
CASE = re.compile(r'^### (\d+)\. \S+ (\w+)\s*$')
# Lines that quote or restate a judgement; their numbers are hidden.
REASON_LINES = ('- **判分理由**', '- **答案内容原判**', '- **执行依据核验**')
NUMBER = re.compile(r'(?<![#A-Za-z0-9_.])\d[\d,]*(?:\.\d+)?%?')
# A number right after these words is a reference to a case, call or suggestion, not a value.
REFERENCES = ('用例', '调用', '#', '第', '建议', '批')
HIDDEN = '〈数值〉'
AGENT_SECTION = '## 智能体执行问题'


def hide_numbers(text):
    """The text with every value hidden: numbers with two or more digits, decimals and percentages."""
    def replace(match):
        value = match.group(0)
        if text[:match.start()].rstrip().endswith(REFERENCES):
            return value
        digits = sum(ch.isdigit() for ch in value)
        return HIDDEN if digits >= 2 or '.' in value or '%' in value else value
    return NUMBER.sub(replace, str(text))


def report(text):
    """The report without passed cases, its judge reasons without numbers."""
    lines, kept, passed, case, in_reason = text.split('\n'), [], 0, None, False
    for line in lines:
        heading = CASE.match(line)
        if heading or line.startswith(('## ', '### ')):
            case = heading.group(2) if heading else None
            in_reason = False
            if case == 'pass':
                passed += 1
        if case == 'pass':
            continue
        if case and line.startswith('- **'):
            in_reason = line.startswith(REASON_LINES)
        elif case and line and not line.startswith('  '):
            in_reason = False
        kept.append(hide_numbers(line) if case and in_reason else line)
    body = '\n'.join(kept)
    note = (f'> 给建模的版本：已通过的 {passed} 条用例不列出明细（题面与标准答案不导出）；判分理由中的数值已隐去。'
            if passed else '> 给建模的版本：判分理由中的数值已隐去。')
    for marker in ('## 逐用例明细\n', '## 错误问答\n'):
        if marker in body:
            return body.replace(marker, f'{marker}\n{note}\n', 1)
    return body.rstrip('\n') + f'\n\n{note}\n'


def answers(text):
    """The answers of the cases that did not pass, their reasons without numbers."""
    value = json.loads(text)
    kept = []
    for item in value.get('answers') or []:
        if item.get('verdict') == 'pass':
            continue
        item = dict(item, reason=hide_numbers(item.get('reason') or ''))
        for key in ('answer_judgement', 'execution_verification'):
            if isinstance(item.get(key), dict) and item[key].get('reason'):
                item[key] = dict(item[key], reason=hide_numbers(item[key]['reason']))
        kept.append(item)
    return json.dumps(dict(value, answers=kept), ensure_ascii=False, indent=2)


def suggestions(text):
    """The suggestions without the agent-execution section."""
    if AGENT_SECTION not in text:
        return text
    head, _, rest = text.partition(AGENT_SECTION)
    _, newline, tail = rest.partition('\n## ')
    return head.rstrip('\n') + ('\n\n## ' + tail if newline else '\n')


def derived(values):
    """The modeling copies of whichever of the report, answers and suggestions ``values`` holds."""
    render = {'report.md': report, 'answers.json': answers, 'suggestions.md': suggestions}
    out = {}
    for name, body in values.items():
        target = NAMES.get(name)
        renderer = render.get(name)
        if target and renderer and body is not None:
            out[target] = renderer(body)
    return out
