"""What the consumer's ``api_gateway`` provider and planner check, restated as plain functions.

The conditions follow agent-solution ``common/knowledge-scaffold/consumer/backend`` (origin/main):
``shared_capabilities/business_data/providers/api_gateway.py`` (``_parse_catalog_response``,
``_catalog_header_is_valid``, ``_catalog_operation_is_valid``, ``query_structured``) and
``agent/tools/business_data/api_gateway/operation_planner.py`` (``plan_catalog_query``) and
``mapping_resolver.py`` (requested fields). Each function returns an error code (the consumer's) or the
result; a test failing here means the consumer would refuse onto-data's answer.

The ``query`` / ``question`` text below is what the consumer plans from: the user's latest message
(``business_data_search._latest_user_request``), not the model's tool argument — in kb-suite, consumer-adapter's
rendered request with instructions and knowledge-base passages around the question.
"""

from __future__ import annotations

import re
from typing import Any

from jsonschema import ValidationError, validate

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{1,127}|(?<!\d)\d{4}(?!\d)")


class Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def check_catalog(payload: Any, profile: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise Refused("invalid_json")
    header_ok = (payload.get("protocol_version") == "1.0" and str(payload.get("profile") or "") == profile
                 and str(payload.get("revision") or "").strip() and isinstance(payload.get("resources"), list))
    if not header_ok:
        raise Refused("invalid_catalog")
    seen = set()
    for resource in payload["resources"]:
        if not isinstance(resource, dict) or not str(resource.get("id") or "").strip():
            raise Refused("invalid_catalog")
        rid = str(resource["id"]).strip()
        if rid in seen or not isinstance(resource.get("operations"), list):
            raise Refused("invalid_catalog")
        seen.add(rid)
        ops = set()
        for op in resource["operations"]:
            if not _operation_ok(op):
                raise Refused("invalid_catalog")
            if str(op["id"]).strip() in ops:
                raise Refused("invalid_catalog")
            ops.add(str(op["id"]).strip())
    return payload


def _operation_ok(op: Any) -> bool:
    if not isinstance(op, dict) or not str(op.get("id") or "").strip():
        return False
    if not isinstance(op.get("input_schema"), dict):
        return False
    return isinstance(op.get("output_fields"), list) and bool(op.get("output_fields"))


def _returns_all(op: Any, requested: list[str]) -> bool:
    if not isinstance(op, dict) or not isinstance(op.get("output_fields"), list):
        return False
    return set(requested).issubset({str(item) for item in op["output_fields"]})


def requested_fields(field_keys: list[str], query: str) -> list[str]:
    """``mapping_resolver``: the mapping file's field keys that appear in the query text."""
    out = []
    for key in field_keys:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            hit = re.search(r"(?<![A-Za-z0-9_]){}(?![A-Za-z0-9_])".format(re.escape(key)), query) is not None
        else:
            hit = key in query
        if hit and key not in out:
            out.append(key)
    return out


def plan(catalog: dict[str, Any], resource_id: str, requested: list[str], field_keys: list[str],
         question: str, max_rows: int = 100) -> dict[str, Any]:
    revision = str(catalog.get("revision") or "").strip()
    if not revision:
        raise Refused("INVALID_CATALOG")
    resources = [r for r in catalog.get("resources") or [] if isinstance(r, dict)]
    matches = [r for r in resources if str(r.get("id") or "") == resource_id]
    if len(matches) != 1:
        raise Refused("UNKNOWN_RESOURCE" if not matches else "RESOURCE_AMBIGUOUS")
    if not requested:
        raise Refused("OPERATION_NOT_RESOLVED")
    candidates = [op for op in matches[0]["operations"] if _returns_all(op, requested)]
    if not candidates:
        raise Refused("OPERATION_NOT_RESOLVED")
    if len(candidates) > 1:
        raise Refused("OPERATION_AMBIGUOUS")
    operation = candidates[0]
    schema = operation.get("input_schema")
    excluded = {*field_keys, *requested, *(schema.get("properties") or {}).keys()}
    arguments = _extract(question, schema, excluded)
    return {"resource": resource_id, "operation": operation["id"], "arguments": arguments, "revision": revision,
            "max_rows": max_rows}


def _extract(question: str, schema: dict[str, Any], excluded: set[str]) -> dict[str, Any]:
    required, properties = schema.get("required"), schema.get("properties")
    if not isinstance(required, list) or not isinstance(properties, dict):
        raise Refused("INVALID_CATALOG")
    tokens = _TOKEN_RE.findall(question)
    arguments, missing = {}, []
    for name in required:
        definition = properties.get(name)
        if not isinstance(definition, dict):
            raise Refused("INVALID_CATALOG")
        extractor = definition.get("x-extractor") if isinstance(definition.get("x-extractor"), dict) else {}
        pattern = str(extractor.get("pattern") or definition.get("pattern") or "").strip()
        if not pattern:
            missing.append(name)
            continue
        compiled = re.compile(pattern)
        if extractor:
            group = str(extractor.get("group") or "value").strip()
            found = []
            for match in compiled.finditer(question):
                try:
                    value = match.group(group)
                except (IndexError, KeyError):
                    value = match.group(0)
                if value:
                    found.append(str(value))
        else:
            found = [t for t in tokens if compiled.fullmatch(t)]
        found = list(dict.fromkeys(v for v in found if v not in excluded))
        if len(found) != 1:
            missing.append(name)
            continue
        arguments[name] = found[0]
    if missing:
        raise Refused("MISSING_ARGUMENTS")
    try:
        validate(instance=arguments, schema=dict(schema))
    except ValidationError as exc:
        raise Refused("VALIDATION_FAILED") from exc
    return arguments


def check_query(status_code: int, payload: Any, *, request_id: str, revision: str, max_rows: int) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise Refused("invalid_json")
    if payload.get("protocol_version") != "1.0":
        raise Refused("invalid_protocol_version")
    if status_code >= 400 or payload.get("status") != "succeeded":
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        raise Refused(str(error.get("code") or "http_error"))
    if str(payload.get("request_id") or "") != request_id:
        raise Refused("request_id_mismatch")
    data = payload.get("data")
    if not (isinstance(data, dict) and isinstance(data.get("schema"), list) and isinstance(data.get("rows"), list)):
        raise Refused("invalid_payload")
    names = []
    for item in data["schema"]:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            raise Refused("invalid_schema")
        name = str(item["name"]).strip()
        if name in names:
            raise Refused("invalid_schema")
        names.append(name)
    for row in data["rows"]:
        if not isinstance(row, dict) or not set(row).issubset(set(names)):
            raise Refused("invalid_payload")
    if len(data["rows"]) > max_rows:
        raise Refused("response_too_large")
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        raise Refused("invalid_payload")
    if str(metadata.get("config_revision") or "").strip() != revision:
        raise Refused("revision_mismatch")
    if "row_count" in metadata and metadata.get("row_count") != len(data["rows"]):
        raise Refused("invalid_payload")
    page = payload.get("page")
    if page is not None:
        if not isinstance(page, dict) or not isinstance(page.get("truncated"), bool):
            raise Refused("invalid_payload")
        if page.get("next_cursor") is not None and not isinstance(page.get("next_cursor"), str):
            raise Refused("invalid_payload")
    return data


def project(data: dict[str, Any], primary_key: list[str], requested: list[str]) -> dict[str, Any]:
    """``api_gateway_search._project_allowed_data``: every requested field must be in the schema."""
    allowed = set(primary_key) | set(requested)
    schema = [i for i in data["schema"] if str(i.get("name") or "") in allowed]
    if set(requested) - {i["name"] for i in schema}:
        raise Refused("INVALID_PROVIDER_RESULT")
    return {"schema": schema, "rows": [{k: v for k, v in r.items() if k in allowed} for r in data["rows"]]}
