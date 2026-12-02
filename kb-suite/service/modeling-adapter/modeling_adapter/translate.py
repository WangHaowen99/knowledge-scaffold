"""Engine data -> contract shapes (modeling-agent/v1 §4, §6). Pure functions, no I/O.

The steps of the contract and the onto-modeling flow nodes they stand for:

| step | node | title |
|---|---|---|
| research | core.research | 资料分析 |
| objects | core.object | 提取对象 |
| operations | core.operation | 提取操作 |
| rules_metrics | core.metric | 提取规则与指标 |
| validate | core.validate | 校验 |
| publish | core.publish | 发布 |
"""

from __future__ import annotations

import hashlib
import re
from typing import Iterable

STEPS: tuple[tuple[str, str, str], ...] = (
    ("research", "资料分析", "core.research"),
    ("objects", "提取对象", "core.object"),
    ("operations", "提取操作", "core.operation"),
    ("rules_metrics", "提取规则与指标", "core.metric"),
    ("validate", "校验", "core.validate"),
    ("publish", "发布", "core.publish"),
)
STEP_IDS = tuple(step for step, _, _ in STEPS)
TITLE = {step: title for step, title, _ in STEPS}
NODE = {step: node for step, _, node in STEPS}
STEP_OF_NODE = {node: step for step, _, node in STEPS}
# the steps a run drives; publishing is a separate call
BUILD_STEPS = STEP_IDS[:-1]
# the engine's incremental-update node: not one of the contract steps (see runs.py)
UPDATE_NODE = "core.update"
# the argument of the research command's append variant (「追加资料分析」, ``ontology-research.md`` Step 1)
RESEARCH_APPEND = "追加"
# materials named in the research round of a later build; more are counted
UNREAD_NAMED = 20

KINDS = ("object", "operation", "rule", "metric", "script")
PLURAL = {"object": "objects", "operation": "operations", "rule": "rules", "metric": "metrics", "script": "scripts"}
# entry kinds each step is about (its sentence and result)
STEP_KINDS = {"objects": ("object",), "operations": ("operation",), "rules_metrics": ("rule", "metric")}
# share of entries with a source anchor from which the provenance line counts as fine
PROVENANCE_OK = 0.8
GATE_STATUS = {"pass": "ok", "warn": "warn", "fail": "fail"}
STRUCTURE_GATES = ("package_structure", "deterministic_contract", "solver_contract")
TEXT_MAX = 2000
NAMES_SHOWN = 3
# entries listed per kind of change in a ``changes`` event (the counts stay whole)
CHANGES_MAX = 500

_LINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
_FENCE = re.compile(r"```.*?```", re.S)
_ANCHOR = re.compile(r"(?:file:)?(resource/[^\s`'\"<>()\[\]（）「」『』，。；、]+)")
_TAG = re.compile(r"\s*[（(](推荐|保守|recommended)[)）]\s*$", re.I)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_PLACE = re.compile(r"#([^\s`'\"<>()\[\]（）「」『』，。；、：]+)")
_PAGE_WORD = re.compile(r"p(?:age)?:?(\d+)", re.I)
_PAGE_TEXT = re.compile(r"\s*第\s*(\d+)\s*页")
# the assistant's words that wait for the user (「还有 1 个要你定…等你回答后我照着改」)
_ASKS_USER = re.compile(r"等你|要你|请你|需要你|由你|你来定|你决定|请确认|请回答|回答后|确认后")


# ---------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------


def clean_text(text: str | None, limit: int = TEXT_MAX) -> str:
    """Markdown from the engine -> plain text for a chat line: no code blocks, links as names, no emphasis."""
    out = _FENCE.sub("", str(text or ""))
    out = _LINK.sub(lambda m: m.group(2) or m.group(1), out)
    out = _HEADING.sub("", out).replace("**", "").replace("__", "").replace("`", "")
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def asks_user(text: str | None) -> bool:
    """The assistant's words wait for the user's answer or confirmation."""
    return bool(_ASKS_USER.search(str(text or "")))


def decision_ticket(question_id: str) -> str:
    """A decision's id → how the engine names it to the assistant: ``q3`` →「决定 3」(``decisions.ticket``)."""
    return f"决定 {str(question_id).lstrip('q')}"


def anchors_in(*texts: str | None, paths: Iterable[str] = ()) -> list[str]:
    """``file:resource/...`` anchors written in the text (with or without the ``file:`` prefix).

    The engine's material ``paths`` are found as written (names may hold brackets and spaces); the pattern only
    adds paths that are not the start of one of those (a cut-off name is not an anchor)."""
    found = source_anchors(texts, paths)
    known = [anchor[5:].split("#", 1)[0] for anchor in found]
    for text in texts:
        for match in _ANCHOR.finditer(str(text or "")):
            raw = match.group(1).rstrip(".,;:")
            if any(path.startswith(raw.split("#", 1)[0]) for path in known):
                continue
            anchor = "file:" + raw
            if anchor not in found:
                found.append(anchor)
    return found


def source_anchors(texts: Iterable[str | None], paths: Iterable[str]) -> list[str]:
    """Anchors for the known material ``paths`` written in free text, the place taken from what follows the path.

    ``resource/others/规程（修订）.pdf 第 12 页：…`` → ``file:resource/others/规程（修订）.pdf#p:12``. Other paths
    (an ontology entry, an unknown file) give nothing: onto-hub can only show materials it knows."""
    known = sorted({str(path) for path in paths if path}, key=len, reverse=True)
    found: list[str] = []
    for text in texts:
        text = str(text or "")
        taken: list[tuple[int, int]] = []
        for path in known:
            start = text.find(path)
            while start >= 0:
                end = start + len(path)
                if not any(begin <= start < stop for begin, stop in taken):
                    taken.append((start, end))
                    anchor = f"file:{path}{_place(text[end:])}"
                    if anchor not in found:
                        found.append(anchor)
                start = text.find(path, end)
    return found


def _place(after: str) -> str:
    """The ``#…`` part of an anchor from the text right after a path: ``#p:3`` / ``#page:3`` / ``#L12`` / 「第 3 页」."""
    match = _PLACE.match(after)
    value = match.group(1).rstrip(".,;:") if match else ""
    if value:
        page = _PAGE_WORD.fullmatch(value)
        return f"#p:{page.group(1)}" if page else f"#{value}"
    match = _PAGE_TEXT.match(after)
    return f"#p:{match.group(1)}" if match else ""


def plain_label(label: str | None) -> tuple[str, bool]:
    """(label without a 「（推荐）」「（保守）」 tag, whether it was marked recommended)."""
    text = str(label or "").strip()
    match = _TAG.search(text)
    if not match:
        return text, False
    return text[: match.start()].strip(), match.group(1) in ("推荐", "recommended")


def names_text(names: list[str], limit: int = NAMES_SHOWN) -> str:
    quoted = "".join(f"「{name}」" for name in names[:limit])
    return quoted if len(names) <= limit else f"{quoted}等 {len(names)} 个"


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------


def step_state(node: dict | None) -> str:
    """Engine node state -> contract step state. Imported, not yet reviewed nodes count as not done."""
    if not node:
        return "pending"
    state = str(node.get("state") or "")
    flags = node.get("flags") or {}
    if state == "confirmed":
        return "pending" if flags.get("needs_review") else "done"
    if state == "skipped":
        return "skipped"
    if state in ("running", "pending_confirm"):
        return "running"
    return "pending"


def holds(node: dict | None) -> bool:
    """The node's done check holds on the mainline: FL-01 ``confirmed`` (flagged for review or not), or ``stale``
    (done before its inputs changed)."""
    return str((node or {}).get("state") or "") in ("confirmed", "stale")


def nodes_by_id(flow: dict) -> dict[str, dict]:
    return {str(node.get("id")): node for node in flow.get("nodes") or [] if isinstance(node, dict)}


def node_target(node: dict | None) -> str:
    """The node's first command (a refresh first when it is stale), from FL-01 ``actions``."""
    for action in (node or {}).get("actions") or []:
        target = str(action.get("target") or "")
        if action.get("kind") in ("refresh", "start") and target.startswith("/") and not action.get("verify"):
            return target.strip()
    return ""


def rerun_target(node: dict | None) -> str:
    """The command that runs a node again in a build after the one that did it.

    Research takes its 「追加资料分析」 variant (``/ontology-research 追加``, offered once there is a report): on a
    project with a report the node's primary command only re-checks that report and reads nothing new
    (``ontology-research.md`` Step 1). The other nodes take ``node_target`` (a stale validate gets the engine's
    scoped refresh)."""
    target = node_target(node)
    if str((node or {}).get("id") or "") != NODE["research"] or not target:
        return target
    head = target.split()[0]
    for action in (node or {}).get("actions") or []:
        words = str(action.get("target") or "").split()
        appends = words[:1] == [head] and RESEARCH_APPEND in words[1:]
        if action.get("kind") == "start" and not action.get("verify") and appends:
            return " ".join(words)
    return f"{head} {RESEARCH_APPEND}"


def unread_hint(map_data: dict) -> str:
    """The materials the research report does not cover yet (R-07 ``status`` not ``done``), named for the round
    that appends to the report; empty when there are none."""
    paths = [str(item.get("path")) for item in map_data.get("items") or []
             if item.get("path") and item.get("status") != "done"]
    if not paths:
        return ""
    more = f" 等 {len(paths)} 份" if len(paths) > UNREAD_NAMED else ""
    return f"资料区里这些资料还没读进资料分析，这次要读：{'、'.join(paths[:UNREAD_NAMED])}{more}"


# ---------------------------------------------------------------------------
# questions
# ---------------------------------------------------------------------------


def _options(items: Iterable[dict], *, skip_custom: bool = True, recommended_id: str | None = None) -> list[dict]:
    options = []
    for item in items:
        if not isinstance(item, dict) or (skip_custom and item.get("custom")):
            continue
        label, tagged = plain_label(item.get("label"))
        recommended = bool(item.get("recommended")) or tagged or (
            recommended_id is not None and str(item.get("id")) == str(recommended_id))
        options.append({"id": str(item.get("id")), "label": label, "recommended": recommended})
    return options


def engine_question(question: dict, *, paths: Iterable[str] = (), sources: Iterable[str] = ()) -> dict:
    """onto-modeling ``Question`` (EC-32) -> contract ``question`` data (without ``question_id``).

    ``sources`` are those of the same question in the decision list (the engine does not put them on the card)."""
    title = str(question.get("title") or "请确认")
    background = str(question.get("background_md") or "")
    given = [str(item.get("anchor")) for item in question.get("anchors") or [] if isinstance(item, dict)]
    paths = list(paths)
    anchors = list(dict.fromkeys([*given, *source_anchors(sources, paths), *anchors_in(title, background,
                                                                                       paths=paths)]))
    return {"title": clean_text(title, 400), "background": clean_text(background), "anchors": anchors,
            "options": _options(question.get("options") or []),
            "allow_custom": bool(question.get("allow_custom", True)), "multi": bool(question.get("multi"))}


def blueprint_question(question: dict, *, paths: Iterable[str] = ()) -> dict:
    """A question in the modeling blueprint (BP-01 ``questions[]``): the goal question, or a decision a step
    registered (``recommended`` is the option id, ``sources`` say where in the materials it comes from)."""
    title = str(question.get("title") or "请确认")
    background = str(question.get("background") or "")
    paths = list(paths)
    sources = [str(item) for item in question.get("sources") or [] if isinstance(item, str)]
    anchors = list(dict.fromkeys([*source_anchors(sources, paths), *anchors_in(title, background, paths=paths)]))
    recommended = question.get("recommended")
    return {"title": clean_text(title, 400), "background": clean_text(background), "anchors": anchors,
            "options": _options(question.get("options") or [], skip_custom=False,
                                recommended_id=str(recommended) if recommended else None),
            "allow_custom": True, "multi": False}


def open_decision(questions: Iterable[dict], title: str) -> dict | None:
    """The registered, still unanswered decision a card asks (BP-01 ``questions[]``).

    The engine lets a card through only with the registered title (ADR-0113 question gate), so the title as the
    contract question shows it (``clean_text``) finds it."""
    for item in questions:
        if not isinstance(item, dict) or item.get("answer") or not item.get("id"):
            continue
        if title and clean_text(str(item.get("title") or "请确认"), 400) == title:
            return item
    return None


def decision_reply(card_options: Iterable[dict], decision: dict, answer: dict) -> dict:
    """A card's answer as the decision list takes it (BP-02 ``answers[]`` item without ``question_id``).

    A card first asked in the conversation has the engine's card option ids (``0.0``); the decision list has its
    own (``A``). The same label is the same option (the gate checks that); a label it lacks goes as the user's
    words, as the engine itself records an answer it cannot place."""
    if answer.get("custom_text") and not answer.get("option_id"):
        return {"custom_text": str(answer["custom_text"])}
    chosen = str(answer.get("option_id") or "")
    if not chosen:
        ids = answer.get("option_ids") or []
        chosen = str(ids[0]) if ids else ""
    options = [item for item in decision.get("options") or [] if isinstance(item, dict)]
    if any(str(item.get("id")) == chosen for item in options):
        return {"option_id": chosen}
    label = next((str(item.get("label") or "") for item in card_options if str(item.get("id")) == chosen), "")
    plain = plain_label(label)[0]
    match = next((item for item in options if plain_label(item.get("label"))[0] == plain), None) if plain else None
    if match is not None:
        return {"option_id": str(match.get("id"))}
    return {"custom_text": plain or str(answer.get("custom_text") or "")}


def card_answer(card_options: Iterable[dict], decision: dict, recorded: dict) -> dict:
    """The decision list's answer (answered somewhere else) in the card's terms, for ``question.resolved``."""
    if recorded.get("custom_text") and not recorded.get("option_id"):
        return {"custom_text": str(recorded["custom_text"])}
    chosen = str(recorded.get("option_id") or "")
    label = next((plain_label(item.get("label"))[0] for item in decision.get("options") or []
                  if isinstance(item, dict) and str(item.get("id")) == chosen), "")
    match = next((str(item.get("id")) for item in card_options
                  if str(item.get("id")) == chosen or (label and plain_label(item.get("label"))[0] == label)), "")
    return {"option_id": match} if match else {}


def suspension_question(item: dict) -> dict:
    """An auto-build ``Suspension`` (AB-14) left for a person."""
    background = "；".join(part for part in (str(item.get("reason") or ""), str(item.get("handled_as") or "")) if part)
    title = str(item.get("title") or "请确认")
    return {"title": clean_text(title, 400), "background": clean_text(background),
            "anchors": anchors_in(title, background), "options": _options(item.get("options") or []),
            "allow_custom": bool(item.get("allow_custom", True)), "multi": False}


# ---------------------------------------------------------------------------
# materials
# ---------------------------------------------------------------------------


def material_id(workspace_id: str, path: str) -> str:
    return "mat_" + hashlib.sha256(f"{workspace_id}\n{path}".encode()).hexdigest()[:16]


def folder_of(source: dict | None) -> str:
    if not source:
        return "其他资料"
    folder = str(source.get("folder") or "").strip().strip("/")
    if folder:
        return folder
    return "上传的资料" if source.get("kind") == "upload" else "知识库"


def map_used(item: dict) -> bool:
    """A material counts as used when the research report cites it or entries were drawn from it."""
    counts = item.get("counts") or {}
    return float(item.get("read_pct") or 0) > 0 or bool(counts.get("objects")) or bool(counts.get("rules"))


def read_level(read_pct) -> str:
    value = float(read_pct or 0)
    if value >= 100:
        return "full"
    return "partial" if value > 0 else "none"


def text_state(text: dict | None) -> str:
    """R-01 ``text`` (MaterialText) -> pending | converted | failed. Non-documents are read natively."""
    state = str((text or {}).get("state") or "native")
    if state in ("failed", "unsupported"):
        return "failed"
    if state in ("waiting", "converting", "queued"):
        return "pending"
    return "converted"


def materials_event(map_data: dict, sources: dict[str, dict], done: bool) -> dict:
    """R-07 material map + adapter sources -> contract ``materials`` data, grouped by the source folder."""
    groups: dict[str, dict] = {}
    for item in map_data.get("items") or []:
        folder = folder_of(sources.get(str(item.get("path") or "")))
        # the full folder: onto-hub names it relative to the folder the user chose
        group = groups.setdefault(folder, {"name": folder, "used": 0, "total": 0})
        group["total"] += 1
        group["used"] += 1 if map_used(item) else 0
    return {"groups": list(groups.values()), "read_pct": int(map_data.get("read_pct") or 0), "done": done}


def materials_used(map_data: dict) -> tuple[int, int]:
    items = map_data.get("items") or []
    return sum(1 for item in items if map_used(item)), len(items)


def material_row(workspace_id: str, resource: dict, map_item: dict | None, source: dict | None) -> dict:
    path = str(resource.get("path") or "")
    read_pct = (map_item or {}).get("read_pct") or ((resource.get("coverage") or {}).get("read_pct"))
    return {
        "material_id": material_id(workspace_id, path), "path": path,
        "source": source or {"kind": "upload", "title": str(resource.get("title") or resource.get("name") or path)},
        "state": text_state(resource.get("text")), "read": read_level(read_pct),
        "used": map_used(map_item) if map_item else False,
    }


# ---------------------------------------------------------------------------
# counts, entries, changes
# ---------------------------------------------------------------------------


def counts_of(stats: dict) -> dict:
    return {key: int(stats.get(key) or 0) for key in ("objects", "operations", "rules", "metrics", "scripts")}


def counts_delta(counts: dict, baseline: dict | None) -> dict:
    if not baseline:
        return {}
    return {key: counts[key] - int(baseline.get(key) or 0) for key in counts
            if counts[key] != int(baseline.get(key) or 0)}


def snapshot(rows: list[dict]) -> dict[str, dict]:
    """ST-03 rows -> {entry id: {kind, key, name, updated_at}}."""
    out = {}
    for row in rows:
        entry_id = str(row.get("id") or f"{row.get('kind')}:{row.get('key')}")
        out[entry_id] = {"kind": str(row.get("kind") or ""), "key": str(row.get("key") or ""),
                         "name": str(row.get("name") or row.get("key") or ""), "updated_at": row.get("updated_at")}
    return out


def entries_diff(before: dict[str, dict], after: dict[str, dict]) -> dict:
    added = [after[key] for key in after if key not in before]
    removed = [before[key] for key in before if key not in after]
    modified = [after[key] for key in after
                if key in before and after[key].get("updated_at") != before[key].get("updated_at")]
    return {"added": added, "removed": removed, "modified": modified}


def changes_event(diff: dict) -> dict:
    """Contract ``changes``; ``added_items`` names what ``added`` counts (onto-hub lists it on the publish card)."""
    added: dict[str, int] = {}
    for entry in diff["added"]:
        plural = PLURAL.get(entry["kind"], entry["kind"])
        added[plural] = added.get(plural, 0) + 1
    return {
        "added": added,
        "added_items": [{"type": entry["kind"], "key": entry["key"], "name": entry["name"]}
                        for entry in diff["added"][:CHANGES_MAX]],
        "modified": [{"type": entry["kind"], "key": entry["key"], "name": entry["name"],
                      "summary": f"修改「{entry['name']}」"} for entry in diff["modified"][:CHANGES_MAX]],
        "removed": [{"type": entry["kind"], "key": entry["key"], "name": entry["name"]}
                    for entry in diff["removed"][:CHANGES_MAX]],
    }


def _of_kinds(entries: list[dict], kinds: Iterable[str]) -> list[dict]:
    wanted = set(kinds)
    return [entry for entry in entries if entry["kind"] in wanted]


# ---------------------------------------------------------------------------
# check (PB-01) -> contract check
# ---------------------------------------------------------------------------


def _gate_status(gate: dict) -> str:
    return GATE_STATUS.get(str(gate.get("status") or ""), "warn")


def _structure_item(gates: list[dict]) -> dict:
    statuses = [_gate_status(gate) for gate in gates]
    failing = [gate for gate in gates if _gate_status(gate) == "fail"]
    status = "fail" if failing else ("warn" if "warn" in statuses else "ok")
    value = "通过" if status == "ok" else str((failing or gates)[0].get("summary") or "有问题")
    return {"id": "structure", "label": "结构与引用检查", "status": status, "value": value,
            "blocking": any(bool(gate.get("blocking")) for gate in gates)}


def _mapping_item(gate: dict) -> dict:
    if _gate_status(gate) == "ok":
        return {"id": "mapping", "label": "数据绑定", "status": "ok", "value": "通过", "blocking": False}
    # kb-suite maps data itself (onto-data) and releases with the engine's binding relaxed: never blocks
    return {"id": "mapping", "label": "还没接数据源，属性对不上数据", "status": "warn", "value": "不挡发布",
            "blocking": False}


def provenance_item(with_source: int, total: int) -> dict:
    fine = total == 0 or with_source / total >= PROVENANCE_OK
    return {"id": "provenance", "label": "条目出处", "status": "ok" if fine else "warn",
            "value": f"{with_source} / {total}", "blocking": False}


def check_event(view: dict, provenance: tuple[int, int] | None) -> dict:
    gates = [gate for gate in view.get("gates") or [] if isinstance(gate, dict)]
    by_id = {str(gate.get("id")): gate for gate in gates}
    items: list[dict] = []
    stages = by_id.get("modeling_stages")
    if stages:
        items.append({"id": "stages", "label": "建模阶段", "status": _gate_status(stages),
                      "value": str(stages.get("summary") or ""), "blocking": bool(stages.get("blocking"))})
    structure = [gate for gate in gates if gate.get("id") in STRUCTURE_GATES]
    if structure:
        items.append(_structure_item(structure))
    if provenance is not None:
        items.append(provenance_item(*provenance))
    if "data_binding" in by_id:
        items.append(_mapping_item(by_id["data_binding"]))
    known = {"modeling_stages", "data_binding", *STRUCTURE_GATES}
    for gate in gates:
        if gate.get("id") not in known:
            items.append({"id": f"gate:{gate.get('id')}", "label": str(gate.get("title") or gate.get("id")),
                          "status": _gate_status(gate), "value": str(gate.get("summary") or ""),
                          "blocking": bool(gate.get("blocking"))})
    passed = not any(item["blocking"] and item["status"] == "fail" for item in items)
    return {"passed": passed, "items": items}


def failing_count(check: dict) -> int:
    return sum(1 for item in check.get("items") or [] if item.get("status") == "fail")


# ---------------------------------------------------------------------------
# step results and the progress sentences (contract ``message``)
# ---------------------------------------------------------------------------


def step_result(step: str, *, counts: dict, diff: dict, materials: tuple[int, int] | None = None,
                check: dict | None = None) -> str | None:
    if step == "research":
        return f"{materials[0]} 份" if materials else None
    if step == "validate":
        if check is None:
            return None
        return "通过" if check["passed"] else f"{failing_count(check)} 项没通过"
    kinds = STEP_KINDS.get(step)
    if not kinds:
        return None
    added = _of_kinds(diff["added"], kinds)
    if step != "objects" and added:
        return f"+{len(added)}"
    return str(sum(counts.get(PLURAL[kind], 0) for kind in kinds))


def _objects_sentence(counts: dict, diff: dict, base_label: str) -> str:
    added = _of_kinds(diff["added"], ("object",))
    removed = _of_kinds(diff["removed"], ("object",))
    parts = [f"{counts.get('objects', 0)} 个"]
    if added:
        parts.append(f"新增{names_text([entry['name'] for entry in added])}")
    if removed:
        parts.append(f"去掉 {len(removed)} 个")
    if base_label and not added and not removed:
        parts.append(f"和 {base_label} 一致")
    return "提取对象：" + "，".join(parts) + "。"


def _operations_sentence(counts: dict, diff: dict) -> str:
    added = _of_kinds(diff["added"], ("operation",))
    if added:
        return f"提取操作：新增{names_text([entry['name'] for entry in added])}。"
    return f"提取操作：{counts.get('operations', 0)} 个。"


def _rules_sentence(counts: dict, diff: dict) -> str:
    parts = []
    rules = _of_kinds(diff["added"], ("rule",))
    metrics = _of_kinds(diff["added"], ("metric",))
    modified = _of_kinds(diff["modified"], ("rule", "metric"))
    if rules:
        parts.append(f"新增 {len(rules)} 条规则")
    if metrics:
        parts.append(f"新增 {len(metrics)} 个指标")
    if modified:
        parts.append(f"修改{names_text([entry['name'] for entry in modified])}")
    if not parts:
        parts.append(f"规则 {counts.get('rules', 0)} 条、指标 {counts.get('metrics', 0)} 个")
    return "提取规则与指标：" + "，".join(parts) + "。"


def step_sentence(step: str, *, counts: dict, diff: dict, base_label: str = "",
                  materials: tuple[int, int] | None = None, check: dict | None = None) -> str | None:
    """One line of progress for a finished step, from engine facts only."""
    if step == "research" and materials:
        return f"资料分析：{materials[1]} 份资料，选用 {materials[0]} 份。"
    if step == "objects":
        return _objects_sentence(counts, diff, base_label)
    if step == "operations":
        return _operations_sentence(counts, diff)
    if step == "rules_metrics":
        return _rules_sentence(counts, diff)
    if step == "validate" and check is not None:
        return "校验：通过。" if check["passed"] else f"校验：{failing_count(check)} 项没通过。"
    return None
