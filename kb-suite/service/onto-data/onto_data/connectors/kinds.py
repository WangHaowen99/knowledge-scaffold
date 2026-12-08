"""Connector types and their form fields (contract ontology-data/v1 §3 ``GET /v1/connector-types``)."""

from __future__ import annotations

from typing import Any

from onto_kit.errors import ApiError

RELATIONAL = "relational"
GRAPH = "graph"


def _field(key: str, label: str, *, required: bool = False, secret: bool = False, input_: str = "text",
           placeholder: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "required": required, "secret": secret, "input": input_,
            "placeholder": placeholder}


_PASSWORD = _field("password", "密码", required=True, secret=True, input_="password")
_READONLY = _field("readonly", "只读", input_="switch")
_USER = _field("user", "账号", required=True, placeholder="reader")

TYPES: dict[str, dict[str, Any]] = {
    "postgresql": {
        "type": "postgresql", "label": "PostgreSQL", "kind": RELATIONAL, "default_port": 5432,
        "fields": [_field("host", "地址", required=True, placeholder="db.example.com"),
                   _field("port", "端口", input_="number", placeholder="5432"),
                   _field("database", "数据库", required=True, placeholder="ops"),
                   _field("schema", "模式", placeholder="public"),
                   _USER, _PASSWORD, _READONLY],
    },
    "mysql": {
        "type": "mysql", "label": "MySQL", "kind": RELATIONAL, "default_port": 3306,
        "fields": [_field("host", "地址", required=True, placeholder="db.example.com"),
                   _field("port", "端口", input_="number", placeholder="3306"),
                   _field("database", "数据库", required=True, placeholder="ops"),
                   _USER, _PASSWORD, _READONLY],
    },
    "sqlserver": {
        "type": "sqlserver", "label": "SQL Server", "kind": RELATIONAL, "default_port": 1433,
        "fields": [_field("host", "地址", required=True, placeholder="db.example.com"),
                   _field("port", "端口", input_="number", placeholder="1433"),
                   _field("database", "数据库", required=True, placeholder="ops"),
                   _field("schema", "模式", placeholder="dbo"),
                   _USER, _PASSWORD, _READONLY],
    },
    "neo4j": {
        "type": "neo4j", "label": "Neo4j", "kind": GRAPH, "default_port": 7687,
        "fields": [_field("uri", "地址", required=True, placeholder="bolt://graph.example.com:7687"),
                   _field("database", "数据库", placeholder="neo4j"),
                   _USER, _PASSWORD, _READONLY],
    },
}

MAX_TEXT = 512


def public_types() -> list[dict[str, Any]]:
    return [{k: v for k, v in t.items() if k != "default_port"} for t in TYPES.values()]


def type_of(name: str) -> dict[str, Any]:
    spec = TYPES.get(str(name or ""))
    if spec is None:
        raise ApiError("bad_request", f"不支持的连接器类型：{name}")
    return spec


def secret_keys(type_name: str) -> set[str]:
    return {f["key"] for f in type_of(type_name)["fields"] if f["secret"]}


def config_keys(type_name: str) -> set[str]:
    return {f["key"] for f in type_of(type_name)["fields"] if not f["secret"]}


def _clean_value(field: dict[str, Any], value: Any) -> Any:
    if field["input"] == "switch":
        return value if isinstance(value, bool) else str(value).strip().lower() in {"1", "true", "yes", "on"}
    if field["input"] == "number":
        try:
            number = int(str(value).strip())
        except ValueError as exc:
            raise ApiError("bad_request", f"{field['label']}要填数字") from exc
        return number
    text = str(value).strip()
    if len(text) > MAX_TEXT or any(ord(ch) < 32 for ch in text):
        raise ApiError("bad_request", f"{field['label']}不合法")
    return text


def clean_config(type_name: str, config: dict[str, Any] | None) -> dict[str, Any]:
    """Keep the type's non-secret fields; a secret sent in ``config`` is refused, not stored."""
    spec = type_of(type_name)
    config = dict(config or {})
    leaked = secret_keys(type_name) & set(config)
    if leaked:
        raise ApiError("bad_request", "密码放在 secrets 里提交，不放在 config 里")
    out: dict[str, Any] = {}
    for field in spec["fields"]:
        if field["secret"]:
            continue
        value = config.get(field["key"])
        if value is None or value == "":
            continue
        out[field["key"]] = _clean_value(field, value)
    if out.get("readonly") is False:
        raise ApiError("bad_request", "onto-data 只接只读连接")
    out["readonly"] = True
    return out


def check_required(type_name: str, config: dict[str, Any], secrets: dict[str, str]) -> None:
    for field in type_of(type_name)["fields"]:
        if not field["required"]:
            continue
        source = secrets if field["secret"] else config
        if not source.get(field["key"]):
            raise ApiError("bad_request", f"缺少{field['label']}")


def clean_secrets(type_name: str, secrets: dict[str, Any] | None) -> dict[str, str]:
    allowed = secret_keys(type_name)
    return {k: str(v) for k, v in (secrets or {}).items() if k in allowed and v is not None and str(v) != ""}
