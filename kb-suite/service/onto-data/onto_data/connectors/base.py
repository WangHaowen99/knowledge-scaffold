"""What every connector offers, and the shapes they return."""

from __future__ import annotations

import datetime as dt
import decimal
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from onto_kit.errors import ApiError


@dataclass(frozen=True)
class Limits:
    connect_timeout_s: int = 5
    statement_timeout_s: int = 15
    max_rows: int = 1000


@dataclass
class Source:
    """A connector as the drivers see it: type, non-secret config and decrypted secrets."""

    id: str
    type: str
    config: dict[str, Any]
    secrets: dict[str, str] = field(default_factory=dict)
    name: str = ""


@dataclass
class Check:
    id: str
    ok: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "ok": self.ok, "detail": self.detail}


@dataclass
class Result:
    columns: list[str]
    rows: list[dict[str, Any]]
    truncated: bool
    statement: str
    language: str
    elapsed_ms: int = 0


class ConnectorFailure(ApiError):
    """A driver-level failure (unreachable, refused, timed out, query error) with a message safe to show."""

    def __init__(self, message: str, *, check: str = "error") -> None:
        super().__init__("unavailable", message)
        self.check = check


class Connector(Protocol):
    kind: str

    def test(self) -> list[Check]: ...

    def schema(self, max_tables: int = 500) -> dict[str, Any]: ...

    def close(self) -> None: ...


def plain(value: Any) -> Any:
    """A driver value as JSON: decimals to float, times to ISO 8601, bytes to a placeholder."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    iso = getattr(value, "iso_format", None)
    if callable(iso):
        return iso()
    return str(value)


def safe_message(exc: BaseException, secrets: dict[str, str]) -> str:
    """The first line of a driver error with secret values removed, at most 300 characters."""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    for value in secrets.values():
        if value:
            text = text.replace(value, "***")
    return text[:300]
