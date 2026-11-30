"""What the two settings sections and the prompt context look like (pure functions, no I/O).

Rows follow the demo's settings page: an agent row is avatar, name, "description · v<version>" and a
switch; a shared-settings row is a name and its value.
"""

from __future__ import annotations

from typing import Any, Mapping

from jiuwenswarm.extensions_v2.webui.models import RenderNode

TOGGLE_ACTION = "agent.toggle"
KNOWN_AVATARS = ("kb-modeling", "kb-consumer", "deepanalyze")
CONTEXT_BLOCK = "kbOntoContext"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _count(value: Any) -> int:
    if isinstance(value, list):
        return len(value)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _card(rows: list[RenderNode]) -> RenderNode:
    """The rows of one section; the settings page already draws the card around a section's item."""
    return RenderNode("Box", {"direction": "column", "gap": "sm"}, tuple(rows))


def message(text: str, *, danger: bool = False) -> RenderNode:
    props: dict[str, Any] = {"value": text, "type": "danger" if danger else "secondary"}
    return RenderNode("Text", props)


def agent_row(agent: Mapping[str, Any], avatar_url: str) -> RenderNode:
    agent_id = _text(agent.get("id"))
    name = _text(agent.get("name")) or agent_id
    version = _text(agent.get("version"))
    summary = " · ".join(part for part in (_text(agent.get("description")), f"v{version}" if version else "") if part)
    avatar_props: dict[str, Any] = {"size": 40, "alt": name}
    if avatar_url:
        avatar_props["src"] = avatar_url
    else:
        avatar_props["children"] = name[:1]
    toggle = RenderNode(
        "Switch",
        {"checked": agent.get("enabled") is not False, "ariaLabel": name},
        events={"ui.change": {"id": TOGGLE_ACTION, "args": {"id": agent_id}}},
    )
    label = RenderNode("Box", {"direction": "column", "gap": "none"}, (
        RenderNode("Text", {"value": name, "strong": True}),
        RenderNode("Text", {"value": summary, "type": "secondary", "size": "small"}),
    ))
    left = RenderNode("Box", {"align": "center", "gap": "md"}, (RenderNode("Avatar", avatar_props), label))
    return RenderNode("Box", {"align": "center", "justify": "between"}, (left, toggle))


def agents_view(agents: list[Mapping[str, Any]], avatars: Mapping[str, str], *, note: str = "") -> RenderNode:
    rows: list[RenderNode] = []
    for agent in agents:
        if rows:
            rows.append(RenderNode("Divider"))
        rows.append(agent_row(agent, avatars.get(_text(agent.get("id")), "")))
    if not rows:
        rows.append(message("onto-hub 还没有登记三方智能体"))
    if note:
        rows.append(message(note, danger=True))
    return _card(rows)


def shared_rows(settings: Mapping[str, Any]) -> list[tuple[str, str]]:
    model = settings.get("model") if isinstance(settings.get("model"), dict) else {}
    knowledge = settings.get("knowledge") if isinstance(settings.get("knowledge"), dict) else {}
    datasources = settings.get("datasources") if isinstance(settings.get("datasources"), dict) else {}
    sandbox = settings.get("sandbox") if isinstance(settings.get("sandbox"), dict) else {}
    kbs, packages = _count(knowledge.get("kbs")), _count(knowledge.get("packages"))
    return [
        ("模型", _text(model.get("name")) or "未设置"),
        ("知识", f"{kbs} 个知识库 · {packages} 个本体包"),
        ("数据源", f"{_count(datasources.get('connectors'))} 个连接器"),
        ("沙箱", "已开启" if sandbox.get("enabled") is True else "未开启"),
    ]


def shared_view(settings: Mapping[str, Any]) -> RenderNode:
    rows: list[RenderNode] = []
    for name, value in shared_rows(settings):
        if rows:
            rows.append(RenderNode("Divider"))
        right = RenderNode("Box", {"align": "center", "gap": "sm"}, (
            RenderNode("Text", {"value": value, "type": "secondary"}),
            RenderNode("Icon", {"name": "chevron-right", "size": "small"}),
        ))
        rows.append(RenderNode("Box", {"align": "center", "justify": "between"}, (
            RenderNode("Text", {"value": name, "strong": True}), right,
        )))
    return _card(rows)


def _kb_line(kb: Mapping[str, Any]) -> str:
    name = _text(kb.get("name")) or _text(kb.get("kb_id"))
    folder = kb.get("folder") if isinstance(kb.get("folder"), dict) else None
    if folder is None:
        return name
    documents = _count(folder.get("documents"))
    return f"{name} / {_text(folder.get('name')) or _text(folder.get('path'))}（{documents} 份文档）"


def context_text(context: Mapping[str, Any]) -> str:
    """The session's picks as a short note for the model; "" when nothing is picked."""
    lines: list[str] = []
    for kb in context.get("kbs") or []:
        if isinstance(kb, dict) and _kb_line(kb):
            lines.append(f"- 知识库：{_kb_line(kb)}（kb_id={_text(kb.get('kb_id'))}）")
    package = context.get("package") if isinstance(context.get("package"), dict) else None
    if package:
        mode = "锁定此版本" if package.get("mode") == "locked" else "基于此版本"
        lines.append(f"- 本体包：{_text(package.get('name'))} v{_text(package.get('version'))}"
                     f"（{mode}，package_id={_text(package.get('id'))}）")
    for connector in context.get("connectors") or []:
        if isinstance(connector, dict) and _text(connector.get("name")):
            lines.append(f"- 数据源：{_text(connector.get('name'))}")
    if not lines:
        return ""
    return "用户为本会话选了以下资料，回答时优先使用，并注明出处：\n" + "\n".join(lines)
