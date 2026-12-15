"""校验/追踪/codegen 报告的条目化解析：供评审视图做编号勾选与逐条确认。

报告是 agent 按命令约定生成的 markdown（### 文件名 分组 + 列表条目），
这里做尽力而为的结构化：解析失败的行原样保留为条目，不丢信息。
"""

from __future__ import annotations

import re

ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.、)])\s+(.+)$")
HEADING_RE = re.compile(r"^(#{2,4})\s+(.+)$")
WARN_HINT = re.compile(r"警告|⚠|warning|建议|提示", re.IGNORECASE)
OK_HINT = re.compile(r"^(?:无(?:问题|孤立(?:条目|对象)?|失效(?:引用|链接)?)?|通过(?:(?:全部|所有)?(?:检查|校验))?|没有问题|全部通过|0 个)(?:$|[\s，,。；;：:！!✅✓])")
# 统计行（"判断分支总数：8""推演通过率：100%""未覆盖分支：无"）与通过行不是缺陷条目
STAT_HINT = re.compile(r"[：:]\s*(?:\d+(?:\.\d+)?%?|无)\s*$")
PASS_HINT = re.compile(r"(?:pass|通过)\s*[✅✓]?\s*$", re.IGNORECASE)
SUCCESS_DETAIL = re.compile(r"^(?:(?:reached_end|输入一致)\s*[：:]\s*(?:是|true)|是[/／]否均已覆盖)\s*$", re.I)
TRACE_SUCCESS = re.compile(r"^结论[：:]\s*正常走完[，,].*与推演一致[。.]?$")
TRACE_HASH = re.compile(r"^场景文件哈希.*前后一致[，,].*正文未重写[。.]?$")
_ITEM_PREFIX = re.compile(r"^(?:\[[ xX]\]|✅|🔧|⏭\ufe0f?|[🔴🟡🔵])\s*")
_ISSUE_GROUP = re.compile(r"\.md(?:\s|,|$)|错误|警告|建议|问题|发现|回归|error|warning|issue|finding", re.I)
_METADATA = re.compile(r"^(?:平均推演通过率|推演通过率|详细报告|问题概览|确认时间|资料来源|选择范围|本轮范围|场景文件哈希)[：:]", re.I)
_SUMMARY_GROUP = re.compile(r"^(?:总体统计|统计|统计摘要|检查统计|结果统计|汇总|检查汇总|结果汇总)(?:\s|[：:（(]|$)")
_CHECKBOX = re.compile(r"^\[([ xX])\]\s*")
_RESOLVED_GROUP = re.compile(r"^(?:已失效(?:的问题|问题|项|条目)?|失效问题|已处理(?:的问题|问题)?|已解决(?:的问题|问题)?)(?:$|[\s：:（(])")


def status_of(content: str) -> tuple[str, str]:
    checkbox = _CHECKBOX.match(content)
    if checkbox:
        return ("fixed" if checkbox.group(1) != " " else "pending"), content[checkbox.end():]
    for pattern, status in ((r"^(?:✅|🔧)\s*", "fixed"), (r"^⏭\ufe0f?\s*", "skipped")):
        mark = re.match(pattern, content)
        if mark:
            return status, content[mark.end():]
    return "pending", content


def _markdown_lines(text: str):
    fence = None
    for line in text.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if fence is None:
            yield line


def pending_count(text: str) -> int:
    """Only explicit unchecked tasks enter the inbox or block workflow completion.

    Legacy reports also contain descriptive lists and historical findings without
    task markers. Keep them readable without turning them into new upgrade tasks.
    """
    return sum(item["text"].startswith("[ ]") for item in parse(text)["items"])


def explicit_severity(content: str) -> str | None:
    """标准问题前缀优先于正文关键词；💡 沿用报告 API 的非阻塞 warning 级别。"""
    prefix = content.strip()
    match = _ITEM_PREFIX.match(prefix)
    while match is not None:
        prefix = prefix[match.end():]
        match = _ITEM_PREFIX.match(prefix)
    if prefix.startswith("❌") or re.match(r"E-[A-Z0-9-]+\s", prefix):
        return "error"
    if prefix.startswith(("⚠", "💡")) or re.match(r"W-[A-Z0-9-]+\s", prefix):
        return "warning"
    return None


def _diagram_table_item(line: str) -> tuple[str, str] | None:
    """解析流程图 deep 模式报告的 `| 问题 | 修复建议 |` 表格数据行，跳过表头与分隔行。"""
    stripped = line.strip()
    if not stripped.startswith("|") or "|" not in stripped[1:]:
        return None
    cells = [c.strip() for c in stripped.strip("|").split("|")]
    if len(cells) < 2:
        return None
    if all(re.fullmatch(r":?-+:?", c or "-") for c in cells):
        return None
    issue, advice = cells[0], cells[1]
    if not issue or issue == "问题":
        return None
    return issue, advice


def parse(text: str, *, full_text: bool = False) -> dict:
    """返回 {items: [...], summary} 或 codegen 候选专属结构（自动识别）。"""
    if _is_codegen_report(text):
        return parse_codegen(text)
    items = []
    group = ""
    summary_lines = []
    trace = bool(re.search(r"^#\s+(?:追踪报告|批量追踪汇总|交互模拟报告)", text, re.M))
    schema = bool(re.search(r"^#\s+数据表对照\s*$", text, re.M))
    diagram = bool(re.search(r"^#\s+流程图结构检查报告\s*$", text, re.M))
    decision = bool(re.search(r"^#\s+.*(?:流程选择|流程确认|核心(?:业务)?流程选择|核心流程确认)", text, re.M))
    review = bool(re.search(r"^#{1,2}\s+.*(?:复核|重检)", text, re.M))
    section = ""
    coverage = False
    # 标准模板的元信息/复核摘要在问题分组之前，不应成为待修复问题。
    marked = False
    lines = list(_markdown_lines(text))
    for line in lines:
        match = ITEM_RE.match(line)
        if match and explicit_severity(match.group(1)) is not None:
            marked = True
            break
    for line in lines:
        heading = HEADING_RE.match(line)
        if heading:
            group = heading.group(2).strip()
            if len(heading.group(1)) == 2:
                section = group
            coverage = False
            continue
        if diagram and section == "结构问题详情" and group != section:
            row = _diagram_table_item(line)
            if row is not None:
                issue, advice = row
                content = f"{issue}（修复建议：{advice}）" if advice else issue
                severity = explicit_severity(issue) or ("warning" if WARN_HINT.search(issue) else "error")
                items.append(
                    {
                        "id": len(items) + 1,
                        "group": group,
                        "text": content if full_text else content[:500],
                        "severity": severity,
                    }
                )
                continue
        match = ITEM_RE.match(line)
        if not match:
            if line.strip() and not items and len(summary_lines) < 6:
                summary_lines.append(line.strip())
            continue
        content = match.group(1).strip()
        severity = explicit_severity(content)
        if diagram and section == "无问题的流程图" and severity is None:
            continue
        if severity is None and not _CHECKBOX.match(content):
            if _RESOLVED_GROUP.match(group):
                continue
            if review and (not group or group in {"结论", "复核结论", "复核说明", "复核范围"}):
                continue
        if severity is None and _SUMMARY_GROUP.match(group):
            continue
        if schema and section == "已绑定" and severity is None:
            continue
        if severity is None and _METADATA.match(content):
            continue
        if decision and severity is None and not _ISSUE_GROUP.search(group):
            continue
        if trace and severity is None and section in {"总体统计", "问题热点（按类型聚合）"}:
            continue
        if trace and severity is None and content.startswith("待补场景"):
            severity = "warning"
        if trace and severity is None:
            if TRACE_SUCCESS.match(content) or (section == "场景正文一致性" and TRACE_HASH.match(content)):
                continue
            if section == "场景缺项检查":
                if re.fullmatch(r"未覆盖分支\s*[：:]\s*", content):
                    coverage = True
                    continue
                if content.startswith("未覆盖分支") or (coverage and line[:1].isspace()):
                    if not STAT_HINT.search(content):
                        severity = "warning"
        unmarked_group = (marked and severity is None and not _CHECKBOX.match(content)
                          and not _ISSUE_GROUP.search(group))
        if (unmarked_group and not (trace and section in {"场景缺项检查", "各场景详细步骤", "场景正文一致性"})):
            continue
        _status, body = status_of(content)
        if not content or (severity is None and OK_HINT.match(body)):
            continue
        success_detail = False
        if severity is None:
            success_detail = STAT_HINT.search(body) or PASS_HINT.search(body) or SUCCESS_DETAIL.match(body)
        if success_detail:
            continue
        items.append(
            {
                "id": len(items) + 1,
                "group": group,
                "text": content if full_text else content[:500],
                "severity": severity or ("warning" if WARN_HINT.search(content) else "error"),
            }
        )
    return {"items": items, "summary": " ".join(summary_lines)[:300]}


# ---- codegen 候选报告专属解析（对准 script-candidate-agent 的报告契约） ----


def _is_codegen_report(text: str) -> bool:
    head = text[:400]
    return "脚本化候选扫描" in head or "codegen-candidates" in head


def _table_rows(block: str) -> list[list[str]]:
    rows = []
    for line in block.splitlines():
        if "|" not in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-+:?", c or "-") for c in cells):
            continue  # 分隔行
        rows.append(cells)
    return rows[1:] if rows else []  # 去表头


def _section_blocks(text: str) -> dict[str, str]:
    blocks: dict[str, str] = {}
    current = ""
    for line in text.splitlines():
        heading = HEADING_RE.match(line)
        if heading:
            current = heading.group(2).strip()
            blocks[current] = ""
            continue
        if current:
            blocks[current] += line + "\n"
    return blocks


def parse_codegen(text: str) -> dict:
    """✅ 表编号的候选按流程给出：生成脚本的 operation、覆盖的子操作、类型、输入、输出，
    供勾选后组装 `/ontology-codegen operation名...` 指令（一个 operation 一个脚本，没有片段）。
    ⚠️ 部分适合要先拆子操作，报告里不编号，不进候选。"""
    candidates = []
    unsuitable = []
    generated = []
    for title, block in _section_blocks(text).items():
        if title.startswith("✅") or title.startswith("⚠️"):
            verdict = "适合" if title.startswith("✅") else "部分适合"
            for cells in _table_rows(block):
                if len(cells) < 6 or not cells[0].isdigit():
                    continue
                candidates.append(
                    {
                        "id": int(cells[0]),
                        "operation": cells[1],
                        "covers": cells[2],
                        "type": cells[3],
                        "inputs": cells[4].strip("`"),
                        "outputs": cells[5].strip("`"),
                        "note": cells[6] if len(cells) > 6 else "",
                        "verdict": verdict,
                    }
                )
        elif title.startswith("❌"):
            for cells in _table_rows(block):
                if len(cells) >= 2:
                    unsuitable.append({"operation": cells[0], "reason": cells[1]})
        elif title.startswith("📦"):
            for cells in _table_rows(block):
                if len(cells) >= 2:
                    generated.append(
                        {"operation": cells[0], "scripts": cells[1].replace("<br>", "、")}
                    )
    summary = next((l.strip() for l in text.splitlines() if l.strip().startswith("共扫描")), "")
    return {
        "type": "codegen",
        "summary": summary,
        "candidates": candidates,
        "unsuitable": unsuitable,
        "generated": generated,
        "items": [],  # 兼容通用评审的消费方
    }
