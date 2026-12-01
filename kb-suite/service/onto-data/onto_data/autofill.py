"""Fill the connector form from a pasted description (contract ontology-data/v1 §3 ``autofill``).

Passwords are cut out of the text before anything else, so neither the model nor the log sees them; the
answer only ever contains the type's non-secret fields. With a model configured the fields are extracted
as typed output; without one (or when it fails) regular expressions read connection strings,
``host:port``, database names and accounts. A structure file attached (Cypher, SQL DDL) gives a
``schema_preview`` with the node and relationship types or tables it declares.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field

from onto_kit.errors import ApiError

from .connectors import kinds
from .llm import Llm, data_text, fenced

MAX_ATTACHMENT = 200 * 1024
HUMAN_ONLY_NOTE = "密码由你填写，AI 不读取"

SCHEME_TYPES = {"postgresql": "postgresql", "postgres": "postgresql", "pg": "postgresql", "mysql": "mysql",
                "mariadb": "mysql", "sqlserver": "sqlserver", "mssql": "sqlserver", "bolt": "neo4j",
                "bolt+s": "neo4j", "bolt+ssc": "neo4j", "neo4j": "neo4j", "neo4j+s": "neo4j", "neo4j+ssc": "neo4j"}
WORD_TYPES = (("neo4j", "neo4j"), ("cypher", "neo4j"), ("图数据库", "neo4j"), ("postgres", "postgresql"),
              ("pgsql", "postgresql"), ("mysql", "mysql"), ("mariadb", "mysql"), ("sql server", "sqlserver"),
              ("sqlserver", "sqlserver"), ("mssql", "sqlserver"))
PORT_TYPES = {5432: "postgresql", 3306: "mysql", 1433: "sqlserver", 7687: "neo4j"}

_URI = re.compile(r"(?:jdbc:)?([a-z][a-z0-9+]*)://[A-Za-z0-9._~:/?#@!$&*+;=%-]+", re.I)
_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(password|passwd|pwd|secret|token)\s*[=:：]\s*\S+"),
    re.compile(r"(密码|口令)\s*[=:：是为]?\s*\S+"),
    re.compile(r"(?i)(://[^\s:/@]+):[^\s@/]+@"),
)
_HOST_PORT = re.compile(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,}|\d{1,3}(?:\.\d{1,3}){3})(?::(\d{2,5}))?\b", re.I)
_LABELLED = {
    "host": re.compile(r"(?i)(?:host|server|地址|主机)\s*[=:：]\s*([^\s,;，；]+)"),
    "port": re.compile(r"(?i)(?:port|端口)\s*[=:：]\s*(\d{2,5})"),
    "database": re.compile(r"(?i)(?:database|dbname|db|数据库|库名)\s*[=:：]\s*([A-Za-z0-9_.-]+)"),
    "user": re.compile(r"(?i)(?:user(?:name)?|uid|账号|用户名?)\s*[=:：]\s*([A-Za-z0-9_.@-]+)"),
    "schema": re.compile(r"(?i)(?:schema|search_path|模式)\s*[=:：]\s*([A-Za-z0-9_]+)"),
}
_CYPHER_NODE = re.compile(r"\(\s*[A-Za-z_]\w*\s*:\s*`?([A-Za-z_][\w]*)`?")
_CYPHER_REL = re.compile(r"\[\s*[A-Za-z_]?\w*\s*:\s*`?([A-Za-z_][\w]*)`?")
_SQL_TABLE = re.compile(r"(?i)create\s+table\s+(?:if\s+not\s+exists\s+)?([`\"\[]?[\w.]+[`\"\]]?)")

FIELD_NAMES = {"host": "地址", "uri": "地址", "port": "端口", "database": "数据库", "schema": "模式", "user": "账号",
               "readonly": "只读"}


class Extraction(BaseModel):
    type: str = Field(description="postgresql | mysql | sqlserver | neo4j")
    fields: dict[str, str] = Field(default_factory=dict, description="非密钥字段：host/port/database/schema/user/uri")


def redact(text: str) -> str:
    out = text or ""
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub(lambda m: (m.group(1) + "@") if m.group(0).endswith("@") else "[已去掉]", out)
    return out


def detect_type(text: str, attachment_name: str = "") -> str | None:
    for match in _URI.finditer(text):
        found = SCHEME_TYPES.get(match.group(1).lower())
        if found:
            return found
    if attachment_name.lower().endswith(".cypher"):
        return "neo4j"
    lowered = text.lower()
    for word, type_name in WORD_TYPES:
        if word in lowered:
            return type_name
    for port, type_name in PORT_TYPES.items():
        if re.search(rf":{port}\b|端口\s*[=:：]?\s*{port}\b|port\s*[=:]\s*{port}\b", text, re.I):
            return type_name
    return None


def rule_extract(type_name: str, text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for match in _URI.finditer(text):
        if SCHEME_TYPES.get(match.group(1).lower()) != type_name:
            continue
        parts = urlsplit(match.group(0).removeprefix("jdbc:"))
        try:
            port = parts.port
        except ValueError:
            continue
        if type_name == "neo4j":
            out["uri"] = f"{parts.scheme}://{parts.hostname}:{port or 7687}" if parts.hostname else ""
        else:
            if parts.hostname:
                out["host"] = parts.hostname
            if port:
                out["port"] = port
        if parts.username:
            out["user"] = unquote(parts.username)
        path = parts.path.strip("/")
        if path:
            out["database"] = path.split("/")[0].split(";")[0]
        break
    for key, pattern in _LABELLED.items():
        found = pattern.search(text)
        if found and key not in out:
            out[key] = int(found.group(1)) if key == "port" else found.group(1)
    if type_name != "neo4j" and "host" not in out:
        found = _HOST_PORT.search(text)
        if found:
            out["host"] = found.group(1)
            if found.group(2):
                out.setdefault("port", int(found.group(2)))
    if type_name == "neo4j" and "uri" not in out and out.get("host"):
        out["uri"] = f"bolt://{out.pop('host')}:{out.pop('port', 7687)}"
    allowed = kinds.config_keys(type_name)
    return {k: v for k, v in out.items() if k in allowed and v not in ("", None)}


def schema_preview(name: str, content: str) -> dict[str, Any] | None:
    lowered = name.lower()
    looks_like_cypher = bool(_CYPHER_NODE.search(content)) and "create table" not in content.lower()
    cypher_like = lowered.endswith(".cypher") or looks_like_cypher
    if cypher_like:
        labels = list(dict.fromkeys(_CYPHER_NODE.findall(content)))
        rels = list(dict.fromkeys(_CYPHER_REL.findall(content)))
        if labels or rels:
            return {"kind": "graph", "labels": labels, "relationship_types": rels,
                    "counts": {"labels": len(labels), "relationship_types": len(rels)}}
    tables = [t.strip("`\"[]") for t in _SQL_TABLE.findall(content)]
    if tables:
        return {"kind": "relational", "tables": list(dict.fromkeys(tables)), "counts": {"tables": len(set(tables))}}
    return None


async def autofill(llm: Llm, *, type_hint: str | None, text: str, attachment: dict[str, Any] | None) -> dict[str, Any]:
    attachment = attachment or {}
    content = str(attachment.get("content") or "")
    name = str(attachment.get("name") or "")
    if len(content.encode("utf-8")) > MAX_ATTACHMENT:
        raise ApiError("payload_too_large", "附件不能超过 200 KB")
    if len((text or "").encode("utf-8")) > MAX_ATTACHMENT:
        raise ApiError("payload_too_large", "说明文字不能超过 200 KB")
    clean_text, clean_content = redact(text or ""), redact(content)
    log: list[dict[str, Any]] = []
    type_name = type_hint if type_hint in kinds.TYPES else None
    config: dict[str, Any] = {}
    used_model = False
    if llm.available:
        extracted = await _model_extract(llm, type_name, clean_text, name, clean_content)
        if extracted is not None and extracted[0] in kinds.TYPES:
            type_name, config, used_model = extracted[0], extracted[1], True
        else:
            log.append({"status": "warn", "text": "模型没有给出可用结果，按规则抽取"})
    else:
        log.append({"status": "warn", "text": "没有配置模型，按规则抽取"})
    if type_name is None:
        type_name = detect_type(clean_text + "\n" + clean_content[:2000], name)
    if type_name is None:
        log.append({"status": "warn", "text": "看不出数据库类型，请手动选择"})
        log.append({"status": "warn", "text": HUMAN_ONLY_NOTE})
        return {"type": None, "config": {}, "log": log}
    rules_found = rule_extract(type_name, clean_text)
    for key, value in rules_found.items():
        config.setdefault(key, value)
    try:
        config = kinds.clean_config(type_name, config)
    except ApiError:
        config = kinds.clean_config(type_name, {k: v for k, v in config.items() if k != "port"})
    label = kinds.type_of(type_name)["label"]
    log.insert(0, {"status": "ok", "text": f"选类型 {label}"})
    filled = [FIELD_NAMES.get(k, k) for k in config]
    log.append({"status": "ok", "text": "填好" + "、".join(dict.fromkeys(filled)), "result": f"{len(config)} 项"})
    out: dict[str, Any] = {"type": type_name, "config": config, "log": log}
    preview = schema_preview(name, clean_content) if clean_content else None
    if preview is not None:
        out["schema_preview"] = preview
        counts = preview["counts"]
        result = (f"节点 {counts['labels']} 类 · 关系 {counts['relationship_types']} 类" if preview["kind"] == "graph"
                  else f"{counts['tables']} 张表")
        log.append({"status": "ok", "text": "读图结构" if preview["kind"] == "graph" else "读表结构", "result": result})
    log.append({"status": "warn", "text": HUMAN_ONLY_NOTE})
    out["source"] = "model" if used_model else "rules"
    return out


async def _model_extract(llm: Llm, type_hint: str | None, text: str, name: str,
                         content: str) -> tuple[str, dict[str, Any]] | None:
    specs = {t: [f["key"] for f in spec["fields"] if not f["secret"]] for t, spec in kinds.TYPES.items()}
    system = ("你从一段数据库连接说明里抽取连接表单的字段。只填非密钥字段，绝不输出密码、口令、令牌。"
              f"各类型可填的字段：{specs}。type 只能取 postgresql、mysql、sqlserver、neo4j。"
              "neo4j 的地址填 uri（如 bolt://host:7687）。找不到的字段不要编造。")
    payload = {"type_hint": type_hint, "text": data_text(text, 4000), "attachment_name": data_text(name, 100),
               "attachment_head": data_text(content, 2000)}
    result = await llm.typed(Extraction, system=system, user=fenced(payload))
    if result is None or result.type not in kinds.TYPES:
        return None
    allowed = kinds.config_keys(result.type) - {"readonly"}
    fields = {k: v for k, v in result.fields.items() if k in allowed and v}
    if "port" in fields:
        digits = re.sub(r"\D", "", str(fields["port"]))
        fields["port"] = int(digits) if digits else None
        if fields["port"] is None:
            fields.pop("port")
    return result.type, fields
