import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, replace
from datetime import datetime, timezone
from time import monotonic

from .client import Client, ClientError, SNAPSHOT_PATHS
from .compare import Comparison, compare_authz
from .config import Config, access_key, enabled
from .mapping import map_snapshot
from .reader import Reader
from .reference import Reference

logger = logging.getLogger(__name__)


class Runner:
    def __init__(self, reader: Reader, client: Client, evaluator: Client, compare_seconds: float = 600):
        self.reader = reader
        self.client = client
        self.evaluator = evaluator
        self.compare_seconds = compare_seconds
        self.last_hash = None
        self.last_comparison_at = None
        self.last_comparison_finished = None
        self.last_comparison = None
        self.comparison_pending = False
        self.latest = None
        self._lock = asyncio.Lock()
        self._queued: asyncio.Future | None = None

    async def once(self, *, force: bool = False) -> bool:
        async with self._lock:
            return await self._run_once(force=force)

    async def sync_now(self, timeout: float = 60.0) -> dict:
        if not self._lock.locked():
            async def _direct() -> dict:
                async with self._lock:
                    await self._run_once(force=True)
                    return dict(self.latest)

            task = asyncio.create_task(_direct(), name="weknora-authz-sync-now")
            return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

        # A sync round is already running; coalesce concurrent immediate sync callers
        # into one follow-up forced round that starts as soon as the current round finishes.
        if self._queued is None or self._queued.done():
            loop = asyncio.get_running_loop()
            future: asyncio.Future = loop.create_future()
            self._queued = future

            async def _followup() -> None:
                try:
                    async with self._lock:
                        if self._queued is future:
                            self._queued = None
                        await self._run_once(force=True)
                        result = dict(self.latest)
                except BaseException as exc:
                    if not future.done():
                        future.set_exception(exc)
                else:
                    if not future.done():
                        future.set_result(result)

            asyncio.create_task(_followup(), name="weknora-authz-sync-now")
        else:
            future = self._queued

        return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)

    async def _run_once(self, *, force: bool = False) -> bool:
        started = monotonic()
        started_at = datetime.now(timezone.utc).isoformat()
        stage = "read"
        deltas = {}
        error = None
        try:
            snapshot = await self.reader.read()
            stage = "map"
            payload = asdict(map_snapshot(snapshot))
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).digest()
            counts = {name: len(rows) for section in payload.values() for name, rows in section.items()}
            unchanged = not force and digest == self.last_hash
            if unchanged:
                logger.info("sync unchanged elapsed=%.3fs counts=%s", monotonic() - started, counts)
                deltas = {name: {"added": 0, "updated": 0, "deleted": 0} for name in SNAPSHOT_PATHS}
            else:
                self.last_hash = None
                for stage in SNAPSHOT_PATHS:
                    deltas[stage] = await self.client.replace(stage, payload[stage])
                    self.comparison_pending |= any(deltas[stage].values())
                    logger.info("sync %s delta=%s", stage, deltas[stage])
                self.last_hash = digest
                logger.info("sync complete elapsed=%.3fs counts=%s", monotonic() - started, counts)
            compare_due = (
                self.last_comparison_finished is None
                or monotonic() - self.last_comparison_finished >= self.compare_seconds
            )
            if force or self.comparison_pending or compare_due:
                stage = "compare"
                result = Comparison(redact_identifiers=True)
                await compare_authz(Reference(snapshot), self.evaluator, result,
                                    context={"operation": "sync:compare", "client": "weknora-authz-sync"})
                comparison = self.last_comparison = result.authz_summary()
                self.last_comparison_at = datetime.now(timezone.utc).isoformat()
                self.last_comparison_finished = monotonic()
                self.comparison_pending = False
                log = logger.warning if comparison["differences"] else logger.info
                log(
                    "sync comparison total=%s matched=%s differences=%s examples=%s",
                    comparison["total"],
                    comparison["matched"],
                    comparison["differences"],
                    comparison["examples"],
                )
        except Exception as exc:
            reason = str(exc) if isinstance(exc, ClientError) else type(exc).__name__
            error = {"stage": stage, "reason": reason}
            logger.error("sync failed stage=%s elapsed=%.3fs error=%s", stage, monotonic() - started, reason)
        self.latest = {
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round((monotonic() - started) * 1000),
            "deltas": deltas,
            "comparison": self.last_comparison if error is None else None,
            "last_comparison_at": self.last_comparison_at,
            "error": error,
        }
        return error is None

    async def run(self, seconds: float):
        while True:
            await self.once()
            await asyncio.sleep(seconds)


@asynccontextmanager
async def configured_runner():
    config = Config.load()
    evaluation_config = replace(config, token=access_key())
    client = Client(config)
    evaluator = Client(evaluation_config)
    try:
        yield Runner(Reader(config.database), client, evaluator, config.compare_seconds), config.seconds
    finally:
        await evaluator.aclose()
        await client.aclose()


@asynccontextmanager
async def background_sync():
    if not enabled():
        yield None
        return
    async with configured_runner() as (runner, seconds):
        task = asyncio.create_task(runner.run(seconds))
        try:
            yield runner
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
