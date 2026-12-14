"""Bind explicit warning acceptance to the exact saved content and base revision."""
import hashlib
import json


def from_history(body: str) -> dict | None:
    raw = next((line.partition(": ")[2] for line in body.splitlines()
                if line.startswith("Onto-Warning-Acceptance: ")), "")
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None  # Older or manually authored commits need not contain valid review metadata.
    if not isinstance(value, dict) or not isinstance(value.get("warnings"), list):
        return None
    return value


def review(body: dict, warnings: list[dict]) -> tuple[dict | None, dict | None]:
    if not warnings or not body.get("review_warnings"):
        return None, None
    payload = {"base": body.get("base_revision"), "content": body.get("content"), "warnings": warnings}
    revision = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    supplied = body.get("warning_acceptance")
    if not isinstance(supplied, dict) or supplied.get("revision") != revision:
        return None, {"warnings": warnings, "warning_revision": revision}
    reason = supplied.get("reason", "")
    if not isinstance(reason, str) or len(reason) > 300:
        raise ValueError("接受提醒的原因不能超过 300 字")
    acceptance = {"revision": revision, "reason": reason.strip(),
                  "warnings": [{"code": item.get("code"), "field": item.get("field")} for item in warnings]}
    return acceptance, None
