"""Install the bundled, immutable DA manual. No user-provided files or destinations."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import sys
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path

import httpx

from .auth import AuthError
from .authz import AuthzUnavailable, Authorization
from .config import get_settings, load_backends
from .manual_bundle import MANUAL_TITLE, bundle
from .registry import Backend, Registry, UpstreamError

logger = logging.getLogger(__name__)
RESOURCE = re.compile(r"dap_[a-zA-Z0-9_.:-]{1,196}")
ERRORS = (AuthError, AuthzUnavailable, UpstreamError, ValueError, OSError, sqlite3.Error, KeyError, TypeError)
REJECTED = {400, 401, 403, 404, 405, 413, 415, 422, 429}
MAX_CONCURRENT_ORGANIZATIONS = 4


@contextmanager
def installation(directory):
    # A separate SQLite writer lock is released by the OS even on process termination.
    # The journal itself must commit immediately before and after every external write.
    with closing(sqlite3.connect(directory / "manual-lock.db", timeout=0)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(directory / "manual-receipts.db", isolation_level=None)) as journal:
            journal.execute("CREATE TABLE IF NOT EXISTS receipts (job TEXT PRIMARY KEY, state TEXT NOT NULL)")
            yield journal


def identifier(value):
    if not isinstance(value, str) or not RESOURCE.fullmatch(value):
        raise ValueError("Invalid DA resource identity")
    return value


def receipt_key(tenant, digest):
    return hashlib.sha256(json.dumps([tenant, digest]).encode()).hexdigest()


class ManualImport:
    def __init__(self, backend: Backend, journal, tenant, digest, chapters):
        self.backend = backend
        self.headers = {"X-Tenant-Id": tenant, "X-Group-Id": tenant}
        self.journal = journal
        self.job = receipt_key(tenant, digest)
        row = journal.execute("SELECT state FROM receipts WHERE job=?", (self.job,)).fetchone()
        self.state = json.loads(row[0]) if row else {"name": "manual-" + uuid.uuid4().hex, "files": {}}
        self.chapters = chapters

    def save(self, pending=None):
        self.state["pending"] = pending
        self.journal.execute("INSERT OR REPLACE INTO receipts VALUES(?,?)", (self.job, json.dumps(self.state)))

    async def request(self, method, path, **kwargs):
        return await self.backend.send(method, path, headers=self.headers, **kwargs)

    async def create_resource(self, pending, path, **kwargs):
        self.save(pending)
        try:
            return await self.request("POST", path, **kwargs)
        except UpstreamError as error:
            # The installer client preserves the transport cause. A 502 alone
            # cannot tell us whether DA committed before the response was lost.
            unsent = isinstance(error.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            adapter_unsent = error.status == 502 and error.code == "request_not_sent"
            if unsent or adapter_unsent or error.status in REJECTED:
                self.save()
            raise

    async def create(self):
        result = await self.create_resource(
            "library", "/v1/kbs", json={"name": self.state["name"], "description": MANUAL_TITLE},
        )
        if result.status_code != 201 or result.json().get("name") != self.state["name"]:
            raise ValueError("DA did not confirm a new manual")
        self.state["kb"] = identifier(result.json()["id"])
        self.save()

    async def upload(self, library, chapter):
        result = await self.create_resource(
            chapter.name, f"/v1/kbs/{library}/documents",
            files={"file": (chapter.name, chapter.data, "text/markdown")},
        )
        doc = result.json()
        if result.status_code != 201 or doc["kb_id"] != library or doc["file_name"] != chapter.name:
            raise ValueError("DA did not confirm a new chapter")
        if doc["id"] in self.state["files"].values():
            raise ValueError("DA did not confirm a new chapter")
        self.state["files"][chapter.name] = identifier(doc["id"])
        self.save()

    async def listing(self, library):
        result = await self.request("GET", f"/v1/kbs/{library}/documents",
                                    params={"limit": 200, "include_summary": False})
        page = result.json()
        rows = page["items"]
        actual = {row["file_name"]: row["id"] for row in rows}
        incomplete = page["total"] != len(rows) or len(actual) != len(rows)
        if incomplete or any(row["kb_id"] != library for row in rows) or actual != self.state["files"]:
            raise ValueError("Unexpected manual inventory")
        return rows

    async def verify(self, library, chapter):
        doc = identifier(self.state["files"][chapter.name])
        original = await self.request("GET", f"/v1/documents/{doc}/file")
        if original.content != chapter.data:
            raise ValueError("Original manual file differs from bundle")
        content = await self.request("GET", f"/v1/documents/{doc}/content")
        if not content.text.strip():
            raise ValueError("Empty manual chapter")
        query = {"kb_ids": [library], "query": chapter.probe, "top_k": len(self.chapters), "include_wiki": False}
        for attempt in range(4):
            hits = (await self.request("POST", "/v1/search", json=query)).json()["items"]
            if any(item.get("kb_id") == library and item.get("doc_id") == doc for item in hits):
                return
            if attempt < 3:
                await asyncio.sleep(2 ** attempt)
        raise ValueError("Manual chapter not searchable")

    async def run(self, existing=None):
        try:
            return await self.import_chapters(existing)
        finally:
            # Report the attempt before a failed upgrade replaces this gateway with the old one.
            name = self.state.get("name", "")
            if self.state.get("pending") and not existing and re.fullmatch("manual-[0-9a-f]{32}", name):
                logger.warning("Unconfirmed DA creation (%s). Review before abandoning this attempt.", name)

    async def import_chapters(self, existing):
        if self.state.get("pending"):
            raise ValueError("Unconfirmed DA creation. Inspect kb_gateway.manuals --pending before retrying")
        if existing and self.state.get("kb") != existing:
            raise ValueError("Manual receipt mismatch")
        if not self.state.get("kb"):
            await self.create()
        library = identifier(self.state["kb"])
        found = (await self.request("GET", f"/v1/kbs/{library}")).json()
        if found["id"] != library or found["name"] != self.state["name"]:
            raise ValueError("Manual registration mismatch")
        await self.listing(library)
        for chapter in self.chapters:
            if chapter.name not in self.state["files"]:
                if existing:
                    raise ValueError("Published manual is incomplete")
                await self.upload(library, chapter)
        retried = set()
        while True:
            rows = await self.listing(library)
            if all(row["parse_status"] == "completed" for row in rows):
                break
            for row in rows:
                if row["parse_status"] not in {"failed", "cancelled"}:
                    continue
                doc = identifier(row["id"])
                if existing or doc in retried:
                    raise ValueError("Manual parsing failed")
                await self.request("POST", f"/v1/documents/{doc}/reprocess")
                retried.add(doc)
            await asyncio.sleep(2)
        for chapter in self.chapters:
            await self.verify(library, chapter)
        return {"kb_id": library, "documents": {d: name for name, d in self.state["files"].items()}}


async def verify_organizations(policy, backend, journal, digest, chapters, items, *, current):
    # Workers share the iterator and the SQLite connection on one event loop.
    # Let in-flight writes finish even if another organization fails.
    queue = iter(items)
    verified = []
    failures = []

    async def worker():
        for item in queue:
            if failures and not current:
                return
            try:
                tenant = item["tenant_id"]
                job = ManualImport(backend, journal, tenant, digest, chapters)
                result = {"tenant_id": tenant, **await job.run(item["kb_id"])}
                if current and not item["active"]:
                    await policy.manual_request("publish", previous=digest, digest=digest, items=[result])
                verified.append(result)
            except ERRORS as error:
                failures.append(error)

    async with asyncio.TaskGroup() as group:
        for _ in range(min(len(items), MAX_CONCURRENT_ORGANIZATIONS)):
            group.create_task(worker())
    if failures:
        raise failures[0]
    return verified


async def reconcile(policy, backend, journal, *, deployment=False, refresh=False):
    digest, chapters = bundle()
    approved = journal.execute("SELECT state FROM receipts WHERE job='published'").fetchone()
    if not deployment and approved != (digest,):
        return
    inventory = await policy.manual_request("inventory", digest=digest, refresh=refresh)
    previous, items = inventory["previous"], inventory["items"]
    # Only an explicit deployment may switch versions. The running worker only
    # provisions organizations which joined the currently published release.
    if not deployment:
        if previous not in (None, digest):
            return
        items = [item for item in items if not item["active"]]
    if not items:
        if deployment:
            journal.execute("INSERT OR REPLACE INTO receipts VALUES('published',?)", (digest,))
        return
    verified = await verify_organizations(
        policy, backend, journal, digest, chapters, items, current=previous == digest,
    )
    if previous != digest:
        await policy.manual_request("publish", previous=previous, digest=digest, items=verified)
    check = await policy.manual_request("inventory", digest=digest, refresh=False)
    if check["previous"] != digest or not all(row["active"] for row in check["items"]):
        raise ValueError("Manual publication incomplete")
    if deployment:
        journal.execute("INSERT OR REPLACE INTO receipts VALUES('published',?)", (digest,))


async def review_pending(policy, journal, output, abandon=None):
    """Inspect only the bundled version. Never adopt or remove a DA resource."""
    digest, _ = bundle()
    inventory = await policy.manual_request("inventory", digest=digest, refresh=False)
    count = 0
    for item in inventory["items"]:
        key = receipt_key(item["tenant_id"], digest)
        row = journal.execute("SELECT state FROM receipts WHERE job=?", (key,)).fetchone()
        state = json.loads(row[0]) if row else {}
        if not state.get("pending") or item["kb_id"] is not None:
            continue
        name = state.get("name", "")
        if not re.fullmatch("manual-[0-9a-f]{32}", name):
            raise ValueError("Manual receipt has an invalid reference")
        if abandon is None:
            operation = "library" if state["pending"] == "library" else "chapter"
            output.info("Pending %s creation (%s)", operation, name)
            count += 1
        elif name == abandon:
            # Preserve the evidence, but start a new attempt with a different random name.
            journal.execute("UPDATE receipts SET job=? WHERE job=?", ("abandoned:" + name, key))
            output.info("Unpublished receipt archived. Retry the deployment.")
            return
    if abandon is not None:
        raise ValueError("Manual receipt is not pending or already registered")
    output.info("Pending unpublished receipts: %d", count)


async def manage_receipts(output, abandon):
    settings = get_settings()
    policy = Authorization(settings)
    try:
        with installation(Path(settings.state_dir)) as journal:
            await review_pending(policy, journal, output, abandon)
    finally:
        await policy.close()


async def install(*, deployment=False, refresh=False, timeout=600):
    settings = get_settings()
    if not (settings.enterprise and settings.manual_enabled and settings.authz_mode == "enforce"):
        return
    # Dedicated provider client for the bundled installer. Never change the
    # registry or delegated principal used by the user-facing endpoints.
    configs = [b for b in load_backends() if b.id == "dap" and b.id_prefix == "dap_" and not b.readonly]
    if not configs:
        raise ValueError("No writable DA provider")
    registry = Registry.from_configs([replace(configs[0], default=True)])
    policy = Authorization(settings)
    try:
        async with asyncio.timeout(timeout):
            while True:
                try:
                    with installation(Path(settings.state_dir)) as journal:
                        await reconcile(policy, registry.get("dap"), journal, deployment=deployment, refresh=refresh)
                    break
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                        raise
                    if not deployment:
                        return
                    await asyncio.sleep(1)
    finally:
        await policy.close()
        await registry.close()


async def follow_organizations():
    refresh = time.monotonic() + 300
    while True:
        await asyncio.sleep(15)
        scan = time.monotonic() >= refresh
        try:
            await install(refresh=scan)
            if scan:
                refresh = time.monotonic() + 300
        except ERRORS as error:
            logger.warning("Manual synchronization pending (%s)", type(error).__name__)


def main():
    parser = argparse.ArgumentParser()
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("timeout", nargs="?", type=int)
    command.add_argument("--pending", action="store_true", help="List unpublished attempts with an unknown outcome")
    command.add_argument("--abandon-pending", metavar="REFERENCE", help="Archive one reviewed, unpublished attempt")
    args = parser.parse_args()
    output = logging.Logger("kb_gateway.manuals", level=logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    if args.pending or args.abandon_pending is not None:
        asyncio.run(manage_receipts(output, args.abandon_pending))
        return
    asyncio.run(install(deployment=True, refresh=True, timeout=args.timeout))
    output.info("Manual installation verified")


if __name__ == "__main__":
    try:
        main()
    except ERRORS as error:
        known = isinstance(error, ValueError) and str(error).startswith(("Manual ", "Unconfirmed DA "))
        reason = str(error) if known else type(error).__name__
        sys.exit(f"Manual installation failed: {reason}")
