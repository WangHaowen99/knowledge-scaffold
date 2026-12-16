"""The gateway's decision log: who, for whom, did what to which knowledge base, and whether it was allowed.

Only calls made for a user are written (with trust off there is nobody to name).
Each line carries the trace id from the delegation token, so a question can be
followed from Swarm through DA to here. Lines go to ``audit.jsonl`` in the state
directory (rotated once at ``MAX_BYTES``) and the latest ``KEEP`` stay in memory
for ``GET /v1/audit``. Queries and document text are never written.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .auth import AuthError
from .authz import Authorization, AuthzUnavailable
from .request_context import EnterpriseRequest
from .trust import Delegation

logger = logging.getLogger(__name__)

MAX_BYTES = 20 * 1024 * 1024
KEEP = 5000


@dataclass
class AuditLog:
    path: Path
    _recent: deque = field(default_factory=lambda: deque(maxlen=KEEP))
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            with self.path.open(encoding="utf-8") as handle:
                for line in deque(handle, maxlen=KEEP):
                    try:
                        self._recent.append(json.loads(line))
                    except ValueError:
                        continue

    def write(self, user: Delegation | None, key: str, action: str, target: str, outcome: str,
              **detail: Any) -> None:
        if user is None:
            return
        entry = {"ts": round(time.time(), 3), "trace": user.trace, "user": user.user, "tenant": user.tenant,
                 "actor": user.actor, "key": key, "action": action, "target": target, "outcome": outcome}
        if detail:
            entry["detail"] = detail
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            self._recent.append(entry)
            if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                self.path.replace(self.path.with_suffix(".jsonl.1"))
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    async def enterprise_event(self, policy: Authorization, entry: EnterpriseRequest, identifier: str,
                               status: int) -> None:
        principal = entry.principal
        operation = entry.operation or "gateway"
        if principal is None:
            logger.warning("enterprise_identity_unresolved", extra={
                "request_id": identifier, "operation": operation, "status_code": status,
            })
            return
        if 200 <= status < 300:
            result = entry.tool_failure or "success"
        else:
            result = "denied" if status in (401, 403, 404) else "error"
        kb_id = next(iter(entry.kbs)) if len(entry.kbs) == 1 else None
        fields = {"request_id": identifier, "operation": operation, "result": result, "status_code": status}
        if kb_id and policy.owns_id(kb_id):
            fields["kb_id"] = kb_id
        if principal.user.trace:
            fields["trace"] = principal.user.trace[:128]
        try:
            self.write(principal.user, principal.name, operation, fields.get("kb_id", ""), result,
                       request_id=identifier, group_id=principal.user.tenant, tenant_id=principal.user.tenant,
                       cache_hit=entry.cache_hit, status_code=status)
        except OSError:
            logger.warning("enterprise_local_audit_failed", extra={"request_id": identifier})
        try:
            await policy.enterprise_post("events", principal, **fields)
        except (AuthError, AuthzUnavailable):
            logger.warning("enterprise_event_failed", extra={"request_id": identifier})

    def query(self, *, tenant: str, trace: str = "", user: str = "", limit: int = 200) -> list[dict]:
        with self._lock:
            items = list(self._recent)

        def wanted(entry: dict) -> bool:
            if entry.get("tenant") != tenant:
                return False
            return (not trace or entry.get("trace") == trace) and (not user or entry.get("user") == user)

        return [entry for entry in reversed(items) if wanted(entry)][:limit]
