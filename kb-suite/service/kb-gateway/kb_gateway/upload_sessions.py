"""Keep deletion ordered after admitted ingests in this gateway process."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from .registry import UpstreamError
from .request_context import user_scope

SESSION_TTL_S = 24 * 3600
LOCK_WAIT_S = 30.0


def normalize_folder(path: str) -> str:
    parts = str(path).replace("\\", "/").split("/")
    if any(part in {".", ".."} for part in parts):
        raise UpstreamError(400, "bad_request", "文件夹路径无效")
    return "/".join(part for part in parts if part)


def _contains(parent: str, path: str) -> bool:
    return not parent or path == parent or path.startswith(parent + "/")


def _cancelled() -> UpstreamError:
    return UpstreamError(409, "upload_cancelled", "该目录的上传已取消，请重新选择文件上传")


@dataclass(eq=False)
class Admission:
    kb_id: str
    folder: str
    batch_id: str = ""
    owner: tuple[str, str] = ("", "")
    cancelled: bool = False
    touched: float = field(default_factory=time.monotonic)


@dataclass
class Batch:
    folders: set[str] = field(default_factory=set)
    touched: float = field(default_factory=time.monotonic)


class UploadSessions:
    def __init__(self) -> None:
        self.sessions: dict[tuple, Admission] = {}
        self.batches: dict[tuple, Batch] = {}
        self.pending: set[Admission] = set()
        self.deleting: set[tuple[str, str, str]] = set()
        self.locks: dict[str, asyncio.Lock] = {}

    def _sweep(self) -> None:
        cutoff = time.monotonic() - SESSION_TTL_S
        self.sessions = {key: item for key, item in self.sessions.items() if item.touched > cutoff}
        self.batches = {key: item for key, item in self.batches.items() if item.touched > cutoff}

    def admit(self, kb_id: str, folder: str, batch_id: str = "") -> Admission:
        self._sweep()
        folder = normalize_folder(folder)
        if len(batch_id) > 128 or any(not (c.isalnum() or c in "-_") for c in batch_id):
            raise UpstreamError(400, "bad_request", "上传批次无效")
        owner = user_scope()
        for deleting_kb, deleting_folder, tenant in self.deleting:
            if deleting_kb == kb_id and tenant == owner[0] and _contains(deleting_folder, folder):
                raise _cancelled()
        if batch_id:
            batch = self.batches.setdefault((kb_id, *owner, batch_id), Batch())
            batch.touched = time.monotonic()
            if any(_contains(path, folder) for path in batch.folders):
                raise _cancelled()
        admission = Admission(kb_id, folder, batch_id, owner)
        self.pending.add(admission)
        return admission

    def register(self, upload_id: str, admission: Admission) -> None:
        self.sessions[(*user_scope(), upload_id)] = admission

    def get(self, upload_id: str) -> Admission:
        admission = self.sessions.get((*user_scope(), upload_id))
        if admission is None or admission.cancelled or time.monotonic() - admission.touched >= SESSION_TTL_S:
            raise _cancelled()
        admission.touched = time.monotonic()
        return admission

    def check(self, admission: Admission) -> None:
        if admission.cancelled:
            raise _cancelled()

    def _lock(self, kb_id: str) -> asyncio.Lock:
        return self.locks.setdefault(kb_id, asyncio.Lock())

    @asynccontextmanager
    async def _exclusive(self, kb_id: str):
        lock = self._lock(kb_id)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=LOCK_WAIT_S)
        except TimeoutError as exc:
            raise UpstreamError(409, "ingest_in_progress", "仍有入库请求等待后端确认，请稍后重试") from exc
        try:
            yield
        finally:
            lock.release()

    @asynccontextmanager
    async def ingest(self, admission: Admission):
        try:
            async with self._exclusive(admission.kb_id):
                self.check(admission)
                yield
        finally:
            self.pending.discard(admission)

    @asynccontextmanager
    async def delete(self, kb_id: str, folder: str):
        folder = normalize_folder(folder)
        # A library owner can delete a folder containing another member's pending uploads.
        # Cancel that folder for the entire tenant while keeping individual session IDs private.
        tenant, _ = user_scope()
        scope = (kb_id, folder, tenant)
        if scope in self.deleting:
            raise UpstreamError(409, "deletion_in_progress", "正在删除该目录")
        self.deleting.add(scope)
        self._sweep()
        for (kb, batch_tenant, _, _), batch in self.batches.items():
            if kb == kb_id and batch_tenant == tenant:
                batch.folders.add(folder)
                batch.touched = time.monotonic()
        for item in [*self.sessions.values(), *self.pending]:
            if item.kb_id == kb_id and item.owner[0] == tenant and _contains(folder, item.folder):
                item.cancelled = True
        try:
            async with self._exclusive(kb_id):
                yield
        finally:
            self.deleting.discard(scope)


async def finish_ingest(operation):
    """A disconnected caller cannot release the deletion barrier before its ingest ends."""
    task = asyncio.ensure_future(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        finally:
            raise
