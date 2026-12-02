"""The package registry: packages, immutable versions, derived views (contract ontology-package/v1).

``Registry`` implements ``RegistryPort`` (the runs part's view of the registry, see the brief
``interfaces.md`` §1.1) and everything the HTTP API in ``registry/api.py`` needs. Methods named in the
port take no caller and do no permission check; the API checks roles with ``registry.access``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from collections import OrderedDict
from typing import Any, Callable, Protocol

from onto_kit.caller import Caller
from onto_kit.delegation import Delegation
from onto_kit.errors import ApiError

from ..clients.data import DataClient
from ..clients.kbgw import KbgwClient
from . import access as acl
from . import diff as diffs
from . import events as ev
from . import materials as mats
from . import provenance as prov
from . import versioning, views
from .mappings import digest, render_zip
from .package import MANIFEST, TYPES, PackageError, ParsedPackage, parse_package
from .store import Store, check_package_id, new_id

logger = logging.getLogger(__name__)

PARSED_CACHE = 16
MAX_NAME = 100
MAX_DESCRIPTION = 2000
DEFAULT_LIMIT, MAX_LIMIT = 50, 200
AGENT_NAMES = {"kb-consumer": "消费", "kb-modeling": "建模", "deepanalyze": "DeepAnalyze", "jiuwen": "Jiuwen"}
AGENT_IDS = {"consumer": "kb-consumer", "modeling": "kb-modeling"}
REQUEST_KINDS = ("add_provenance", "eval_fix")
# kinds whose request names one entry of the version (an eval_fix names failed questions instead)
ENTRY_REQUEST_KINDS = ("add_provenance",)
REQUEST_STATES = ("queued", "running", "done", "failed", "cancelled")
LINEAGE_PREVIEW = 5
LINEAGE_MAX = 200
DIFF_IN_OVERVIEW = 20
# a package whose materials kb-gateway could not give ids is asked again after this long
IDS_RETRY_S = 300.0

# answer guides keep this many history entries; the text is capped like a run's instructions
HISTORY_KEPT = 20
GUIDE_MAX_CHARS = 8000


def join_guide(new: str, old: str) -> str:
    """New guidance first (as RSI evaluated it: candidate prompt, then the guide in force), old tail cut."""
    text = "\n\n".join(part.strip() for part in (new, old) if part and part.strip())
    return text[:GUIDE_MAX_CHARS]



def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def page(limit: int | None, offset: int | None) -> tuple[int, int]:
    limit = DEFAULT_LIMIT if limit is None else limit
    if limit < 1 or limit > MAX_LIMIT or (offset or 0) < 0:
        raise ApiError("bad_request", f"limit 取 1–{MAX_LIMIT}，offset 不能为负")
    return limit, offset or 0


class EvaluationHooks(Protocol):
    """What the registry asks of the evaluation part (``onto_hub.evaluation.service.Evaluations``)."""

    def latest_summary(self, package_id: str, version: str, parent: str | None = None) -> dict | None: ...

    def todos(self, package_id: str, version: str) -> list[dict]: ...

    def settings_view(self, package_id: str) -> dict: ...

    async def update_settings(self, package_id: str, body: Any, caller: Caller) -> dict: ...

    async def on_version_created(self, package_id: str, version: str, *, delegation: Delegation | None,
                                 name: str = "") -> dict | None: ...

    def forget_package(self, package_id: str) -> None: ...


NO_EVAL_SETTINGS = {"set_id": None, "cases": 0, "auto_before_publish": False}


def _zero_counts() -> dict[str, int]:
    return {"objects": 0, "relations": 0, "operations": 0, "rules": 0, "metrics": 0, "scripts": 0}


def _same_entries(parent: ParsedPackage, child: ParsedPackage) -> bool:
    """A revision may differ from its parent only in ``manifest.yaml`` and ``mappings/``."""
    def content(pkg: ParsedPackage) -> dict[str, bytes]:
        return {p: d for p, d in pkg.files.items() if p != MANIFEST and not p.startswith("mappings/")}

    return content(parent) == content(child)


class Registry:
    def __init__(self, store: Store, *, tenant: str = "default", data: DataClient | None = None,
                 kbgw: KbgwClient | None = None, events: ev.EventHub | None = None,
                 evaluations: EvaluationHooks | None = None, max_package_bytes: int = 64 * 1024 * 1024,
                 clock: Callable[[], dt.datetime] | None = None) -> None:
        self.store = store
        self.tenant = tenant
        self.data = data
        self.kbgw = kbgw
        self.events = events or ev.EventHub()
        # set by the app once the evaluation part is installed (it needs the registry first)
        self.evaluations = evaluations
        self.max_package_bytes = max_package_bytes
        self._clock = clock or _utc_now
        self._parsed: OrderedDict[tuple[str, str, str], ParsedPackage] = OrderedDict()
        self._locks: dict[str, asyncio.Lock] = {}
        self._ids_locks: dict[str, asyncio.Lock] = {}
        self._ids_asked: dict[str, float] = {}

    # ---------- rows ----------

    def _now(self) -> str:
        return self._clock().isoformat(timespec="seconds")

    def package_row(self, package_id: str) -> dict[str, Any] | None:
        try:
            check_package_id(package_id)
        except ValueError:
            return None
        return self.store.one("SELECT * FROM packages WHERE id = ?", (package_id,))

    def need_package(self, package_id: str) -> dict[str, Any]:
        row = self.package_row(package_id)
        if row is None:
            raise ApiError("not_found", "本体包不存在")
        return row

    def version_rows(self, package_id: str) -> list[dict[str, Any]]:
        rows = self.store.all("SELECT * FROM versions WHERE package_id = ?", (package_id,))
        order = {v: i for i, v in enumerate(versioning.descending(r["version"] for r in rows))}
        return sorted(rows, key=lambda r: order.get(r["version"], len(order)))

    def version_row(self, package_id: str, version: str) -> dict[str, Any] | None:
        return self.store.one("SELECT * FROM versions WHERE package_id = ? AND version = ?", (package_id, version))

    def need_version(self, package_id: str, version: str) -> dict[str, Any]:
        row = self.version_row(package_id, version)
        if row is None:
            raise ApiError("not_found", f"版本 {version} 不存在")
        return row

    def _lock(self, package_id: str) -> asyncio.Lock:
        return self._locks.setdefault(package_id, asyncio.Lock())

    # ---------- public shapes ----------

    def package_public(self, row: dict[str, Any], role: str | None = None) -> dict[str, Any]:
        versions = self.version_rows(row["id"])
        by_version = {v["version"]: v for v in versions}
        latest = versioning.latest(by_version)
        shown = by_version.get(row["current_version"]) or by_version.get(latest)
        status = "building" if row["building"] else ("published" if versions else "draft")
        out = {
            "id": row["id"], "name": row["name"], "description": row["description"], "status": status,
            "current_version": row["current_version"], "latest_version": latest, "versions_count": len(versions),
            "counts": shown["counts"] if shown else _zero_counts(), "building": row["building"],
            "extends": row["extends"], "owner": {"id": row["owner"], "name": row["owner_name"] or row["owner"]},
            "tenant": row["tenant"], "created_at": row["created_at"], "updated_at": row["updated_at"],
            "revision": row["revision"],
        }
        if role is not None:
            out["access"] = {"role": role}
        return out

    async def version_public(self, row: dict[str, Any], current: str | None,
                             mapping: dict[str, Any] | None = None) -> dict[str, Any]:
        if mapping is None and self.data is not None:
            summary = await self.data.summary(row["package_id"], row["version"])
            mapping = _mapping_health(summary)
        return {
            "version": row["version"], "kind": row["kind"], "parent": row["parent"], "origin": row["origin"],
            "created_at": row["created_at"], "created_by": row["created_by"], "digest": row["digest"],
            "size": row["size"], "is_current": row["version"] == current, "counts": row["counts"],
            "health": {"provenance": row["provenance"], "mapping": mapping,
                       "eval": self._eval_health(row["package_id"], row["version"], row["parent"])},
        }

    # ---------- RegistryPort ----------

    async def get_package(self, package_id: str) -> dict | None:
        row = self.package_row(package_id)
        return None if row is None else self.package_public(row)

    async def get_version(self, package_id: str, version: str) -> dict | None:
        row = self.package_row(package_id)
        found = self.version_row(package_id, version) if row else None
        return None if found is None else await self.version_public(found, row["current_version"])

    async def current_version(self, package_id: str) -> str | None:
        row = self.package_row(package_id)
        return row["current_version"] if row else None

    async def create_package(self, *, name: str, description: str, owner: str, extends: dict | None = None,
                             tenant: str | None = None, owner_name: str = "") -> dict:
        name, description = (name or "").strip(), (description or "").strip()
        if not name or len(name) > MAX_NAME or len(description) > MAX_DESCRIPTION:
            raise ApiError("bad_request", f"name 必填且不超过 {MAX_NAME} 字，description 不超过 {MAX_DESCRIPTION} 字")
        if not (owner or "").strip():
            raise ApiError("bad_request", "owner 不能为空")
        if extends is not None:
            extends = self._check_extends(extends)
        stamp = self._now()
        row = {"id": new_id("pkg"), "tenant": tenant or self.tenant, "name": name, "description": description,
               "owner": owner, "owner_name": owner_name or owner, "created_at": stamp, "updated_at": stamp,
               "revision": 1, "building": {"run_id": None, "progress": None}, "extends": extends,
               "current_version": None, "access": acl.default_access(owner, owner_name),
               "settings": {"eval": {"set_id": None, "cases": 0, "auto_before_publish": False}}}
        with self.store.transaction() as conn:
            Store.insert(conn, "packages", row)
        await self.events.publish(ev.PACKAGE_UPDATED, row["id"], {"change": "created"})
        return self.package_public(self.need_package(row["id"]))

    def _check_extends(self, extends: dict) -> dict:
        package_id, version = str(extends.get("package_id") or ""), str(extends.get("version") or "")
        if self.version_row(package_id, version) is None:
            raise ApiError("bad_request", "extends 指向的包版本不存在")
        return {"package_id": package_id, "version": version}

    async def set_building(self, package_id: str, *, run_id: str | None, progress: dict | None) -> None:
        self.need_package(package_id)
        building = None if run_id is None and progress is None else {"run_id": run_id, "progress": progress}
        with self.store.transaction() as conn:
            Store.update(conn, "packages", {"id": package_id}, {"building": building, "updated_at": self._now()})
        await self.events.publish(ev.BUILDING_PROGRESS, package_id, {"building": building})

    async def register_release(self, package_id: str, *, zip_bytes: bytes, origin: dict,
                               created_by: dict, delegation: Delegation | None = None) -> dict:
        """``delegation``: the publishing user's, for the automatic evaluation (not in the port)."""
        return await self._register(package_id, versioning.RELEASE, zip_bytes, None, origin, created_by,
                                    delegation=delegation)

    async def import_release(self, package_id: str, *, version: str, zip_bytes: bytes, origin: dict,
                             created_by: dict) -> dict:
        """A release that keeps the number it had elsewhere (demo seeding, migrations; not in the API).

        The number must be above every existing version.
        """
        return await self._register(package_id, versioning.RELEASE, zip_bytes, None, origin, created_by, version)

    async def register_revision(self, package_id: str, *, parent: str, origin: dict, created_by: dict,
                                zip_bytes: bytes | None = None, delegation: Delegation | None = None,
                                data_mappings: dict | None = None) -> dict:
        """A mapping revision of ``parent``: same entries, the next patch number (not in the port).

        onto-data registers revisions without a zip and sends its ``object-data-mappings.json`` as
        ``data_mappings``: the parent's entries are reused and attributes onto-data no longer serves
        (marked "不接数据" or missing in the database) are left out of the package's mapping file.
        """
        return await self._register(package_id, versioning.REVISION, zip_bytes, parent, origin, created_by,
                                    delegation=delegation, data_mappings=data_mappings)

    def zip_path(self, package_id: str, version: str) -> str:
        return str(self.store.zip_path(package_id, version))

    async def entries(self, package_id: str, version: str) -> list[dict]:
        package = await self.parsed(package_id, version)
        return [views.entry_base(package, e) for e in package.entries]

    async def relations(self, package_id: str, version: str) -> list[dict]:
        return views.relation_pairs(await self.parsed(package_id, version))

    async def resolve_anchor(self, package_id: str, anchor: str) -> dict | None:
        """The §6 ``doc`` of an anchor.

        None when the anchor's material is unknown or no longer in the knowledge base.
        """
        item = await (await self.resolver(package_id)).item(anchor)
        return item["doc"] if item["resolvable"] else None

    async def source_item(self, package_id: str, anchor: str, quote: str = "") -> dict:
        """The whole §6 provenance item of an anchor (not in the port)."""
        return await (await self.resolver(package_id)).item(anchor, quote)

    async def remember_material(self, package_id: str, *, path: str, source: dict) -> None:
        """Record which document a material path stands for.

        Records of the same document share their ids: modeling registers 「a_b.pdf」 with ids, the seeded
        「a b.pdf」 without; whichever comes second, both end up with the ids.
        """
        self.need_package(package_id)
        parts = prov.split_anchor(f"file:{path}")
        if parts is None:
            raise ApiError("bad_request", f"资料路径不合法：{path!r}")
        path, stamp = parts[0], self._now()
        with self.store.transaction() as conn:
            found = conn.execute("SELECT path, source FROM materials WHERE package_id = ? ORDER BY rowid",
                                 (package_id,)).fetchall()
            rows = {r["path"]: r["source"] for r in found}
            rows[path] = prov.clean_source(source or {})
            borrowed = mats.borrow_ids(rows)
            values = {"source": mats.with_ids(rows[path], borrowed.pop(path, {})), "updated_at": stamp}
            if not Store.update(conn, "materials", {"package_id": package_id, "path": path}, values):
                Store.insert(conn, "materials", {"package_id": package_id, "path": path, **values})
            for other, ids in borrowed.items():
                Store.update(conn, "materials", {"package_id": package_id, "path": other},
                             {"source": mats.with_ids(rows[other], ids), "updated_at": stamp})
        # a new record may be what the others were waiting for
        self._ids_asked.pop(package_id, None)

    async def role_of(self, caller: Caller, package_id: str) -> str | None:
        row = self.package_row(package_id)
        return None if row is None else acl.role_of(caller, row)

    async def note_session(self, package_id: str, version: str, *, session_id: str, agent: str) -> None:
        self.need_version(package_id, version)
        values = {"package_id": package_id, "version": version, "agent": AGENT_IDS.get(agent, agent),
                  "at": self._now()}
        with self.store.transaction() as conn:
            if not Store.update(conn, "sessions", {"session_id": session_id}, values):
                Store.insert(conn, "sessions", {"session_id": session_id, **values})

    async def note_question(self, package_id: str, version: str, *, session_id: str) -> None:
        self.need_version(package_id, version)
        with self.store.transaction() as conn:
            Store.insert(conn, "questions", {"package_id": package_id, "version": version, "session_id": session_id,
                                             "at": self._now()})

    # ---------- more for the runs part (not in the port) ----------

    async def forget_session(self, session_id: str) -> None:
        """The Swarm session is gone: it no longer locks its version (deleting the package becomes possible)."""
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))

    async def pending_requests(self, package_id: str | None = None) -> list[dict]:
        if package_id:
            return self.store.all("SELECT * FROM requests WHERE state = 'queued' AND package_id = ? "
                                  "ORDER BY created_at", (package_id,))
        return self.store.all("SELECT * FROM requests WHERE state = 'queued' ORDER BY created_at")

    async def update_request(self, request_id: str, *, state: str, detail: dict | None = None) -> None:
        if state not in REQUEST_STATES:
            raise ValueError(f"unknown request state {state!r}")
        with self.store.transaction() as conn:
            Store.update(conn, "requests", {"id": request_id}, {"state": state, "detail": detail,
                                                                "updated_at": self._now()})

    async def publish_event(self, type_: str, package_id: str, data: dict | None = None) -> None:
        """For ``mapping.updated`` after a mapping changed elsewhere (onto-data, a data-source card)."""
        if type_ == ev.MAPPING_UPDATED and self.data is not None:
            self.data.forget()
        await self.events.publish(type_, package_id, data)

    # ---------- registration ----------

    async def _register(self, package_id: str, kind: str, zip_bytes: bytes | None, parent: str | None,
                        origin: dict, created_by: dict, number: str | None = None, *,
                        delegation: Delegation | None = None, data_mappings: dict | None = None) -> dict:
        async with self._lock(package_id):
            self.need_package(package_id)
            existing = [r["version"] for r in self.version_rows(package_id)]
            if kind == versioning.RELEASE:
                if not zip_bytes:
                    raise ApiError("bad_request", "发布版本要带包文件")
                version, parent = number or versioning.next_release(existing), versioning.latest(existing)
                if parent is not None and versioning.parse(version) <= versioning.parse(parent):
                    raise ApiError("conflict", f"版本 {version} 不高于已有的 {parent}")
            else:
                if parent not in existing:
                    raise ApiError("bad_request", f"修订的父版本 {parent} 不存在")
                version = versioning.next_revision(parent, existing)
            parsed = await self._parse_upload(package_id, parent if kind == versioning.REVISION else None, zip_bytes)
            data = await asyncio.to_thread(render_zip, parsed, version, data_mappings)
            stored = await asyncio.to_thread(parse_package, data)
            row = {"package_id": package_id, "version": version, "kind": kind, "parent": parent,
                   "origin": origin or {}, "created_at": self._now(), "created_by": created_by or {},
                   "digest": digest(data), "size": len(data), "counts": stored.counts(),
                   "provenance": stored.provenance(),
                   "manifest": {k: v for k, v in stored.manifest.items() if isinstance(v, (str, int, float))}}
            await asyncio.to_thread(self.store.write_zip, package_id, version, data)
            try:
                with self.store.transaction() as conn:
                    Store.insert(conn, "versions", row)
                    changes = {"current_version": version, "updated_at": row["created_at"]}
                    if kind == versioning.RELEASE:
                        changes["building"] = None
                    Store.update(conn, "packages", {"id": package_id}, changes)
            except Exception:  # noqa: BLE001 - remove the orphan file, then re-raise whatever failed
                self.store.zip_path(package_id, version).unlink(missing_ok=True)
                raise
            self._remember_parsed(package_id, version, row["digest"], stored)
        await self.events.publish(ev.VERSION_CREATED, package_id, {"version": version, "kind": kind})
        await self.events.publish(ev.PACKAGE_UPDATED, package_id, {"change": "current_version", "version": version})
        if self.evaluations is not None and delegation is not None:
            # "evaluate before publishing": never raises, a failed start is logged and evented by the hook
            await self.evaluations.on_version_created(package_id, version, delegation=delegation,
                                                      name=str((created_by or {}).get("name") or ""))
        return await self.version_public(self.need_version(package_id, version), version)

    async def _parse_upload(self, package_id: str, parent: str | None, zip_bytes: bytes | None) -> ParsedPackage:
        if zip_bytes is not None and len(zip_bytes) > self.max_package_bytes:
            raise ApiError("payload_too_large", "包文件超过上限")
        base = await self.parsed(package_id, parent) if parent else None
        if zip_bytes is None:
            if base is None:
                raise ApiError("bad_request", "缺少包文件")
            return base
        try:
            parsed = await asyncio.to_thread(parse_package, zip_bytes)
        except PackageError as exc:
            raise ApiError("bad_request", f"包文件无法读取：{exc}") from exc
        if base is not None and not _same_entries(base, parsed):
            raise ApiError("bad_request", "修订版只能改 mappings/，条目内容要和父版本一致")
        return parsed

    # ---------- parsed versions ----------

    def _remember_parsed(self, package_id: str, version: str, sha: str, parsed: ParsedPackage) -> None:
        key = (package_id, version, sha)
        self._parsed[key] = parsed
        self._parsed.move_to_end(key)
        while len(self._parsed) > PARSED_CACHE:
            self._parsed.popitem(last=False)

    async def parsed(self, package_id: str, version: str) -> ParsedPackage:
        row = self.need_version(package_id, version)
        key = (package_id, version, row["digest"])
        found = self._parsed.get(key)
        if found is not None:
            self._parsed.move_to_end(key)
            return found
        path = self.store.zip_path(package_id, version)
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            raise ApiError("internal", f"版本 {version} 的包文件丢失") from exc
        parsed = await asyncio.to_thread(parse_package, data)
        self._remember_parsed(package_id, version, row["digest"], parsed)
        return parsed

    async def resolver(self, package_id: str) -> prov.Resolver:
        return prov.Resolver(self.kbgw, await self.material_sources(package_id))

    def _material_rows(self, package_id: str) -> dict[str, dict[str, Any]]:
        rows = self.store.all("SELECT path, source FROM materials WHERE package_id = ? ORDER BY rowid",
                              (package_id,))
        return {r["path"]: r["source"] for r in rows}

    async def material_sources(self, package_id: str) -> dict[str, dict[str, Any]]:
        """The package's material records (path → source, in recorded order), knowledge-base ids filled in.

        A record of a knowledge-base document without ``doc_id`` (a seeded package names its documents only) takes
        the ids of another record of the same document, else they are looked up in kb-gateway by knowledge base
        name, folder and title. Found ids are written to the record, so this costs nothing once every record has
        them; a package kb-gateway could not complete is asked again after ``IDS_RETRY_S``. While one read looks
        ids up, the others go on with the records as they are.
        """
        rows = self._material_rows(package_id)
        lock = self._ids_locks.setdefault(package_id, asyncio.Lock())
        if not any(mats.needs_ids(s) for s in rows.values()) or lock.locked():
            return rows
        async with lock:
            rows = self._material_rows(package_id)
            found = mats.borrow_ids(rows)
            missing = {p: s for p, s in rows.items() if p not in found and mats.needs_ids(s)}
            asked = self._ids_asked.get(package_id)
            due = asked is None or time.monotonic() - asked >= IDS_RETRY_S
            if missing and self.kbgw is not None and due:
                self._ids_asked[package_id] = time.monotonic()
                found.update(await mats.look_up(self.kbgw, missing))
            if found:
                self._write_ids(package_id, found)
            return self._material_rows(package_id) if found else rows

    def _write_ids(self, package_id: str, found: dict[str, mats.Ids]) -> None:
        """Add ids to records that still lack them (a registration meanwhile wins)."""
        stamp = self._now()
        with self.store.transaction() as conn:
            for path, ids in found.items():
                row = conn.execute("SELECT source FROM materials WHERE package_id = ? AND path = ?",
                                   (package_id, path)).fetchone()
                if row is None or not mats.needs_ids(row["source"]):
                    continue
                Store.update(conn, "materials", {"package_id": package_id, "path": path},
                             {"source": mats.with_ids(row["source"], ids), "updated_at": stamp})
        logger.info("filled knowledge-base ids of %d materials", len(found))

    # ---------- packages (API) ----------

    def list_packages(self, caller: Caller) -> list[tuple[dict[str, Any], str]]:
        if caller.user is None:
            rows = self.store.all("SELECT * FROM packages ORDER BY updated_at DESC")
        else:
            rows = self.store.all("SELECT * FROM packages WHERE tenant = ? ORDER BY updated_at DESC",
                                  (caller.tenant,))
        visible = []
        for row in rows:
            role = acl.role_of(caller, row)
            if role is not None:
                visible.append((row, role))
        return visible

    async def patch_package(self, package_id: str, body: dict[str, Any], if_match: str | None) -> dict:
        row = self.need_package(package_id)
        self._check_revision(row, if_match)
        values: dict[str, Any] = {}
        if "name" in body:
            values["name"] = str(body.get("name") or "").strip()
            if not values["name"] or len(values["name"]) > MAX_NAME:
                raise ApiError("bad_request", f"name 必填且不超过 {MAX_NAME} 字")
        if "description" in body:
            values["description"] = str(body.get("description") or "").strip()[:MAX_DESCRIPTION]
        return await self._update_package(row, values, "details")

    @staticmethod
    def _check_revision(row: dict[str, Any], if_match: str | None) -> None:
        if if_match is None:
            return
        value = if_match.strip()
        value = value[2:] if value.startswith("W/") else value
        if value.strip('"') != str(row["revision"]):
            raise ApiError("conflict", "本体包已被别人修改，请刷新后再试")

    async def _update_package(self, row: dict[str, Any], values: dict[str, Any], change: str) -> dict:
        values = {**values, "revision": row["revision"] + 1, "updated_at": self._now()}
        with self.store.transaction() as conn:
            if not Store.update(conn, "packages", {"id": row["id"], "revision": row["revision"]}, values):
                raise ApiError("conflict", "本体包已被别人修改，请刷新后再试")
        await self.events.publish(ev.PACKAGE_UPDATED, row["id"], {"change": change})
        return self.need_package(row["id"])

    async def delete_package(self, package_id: str) -> None:
        self.need_package(package_id)
        locked = self.store.scalar("SELECT COUNT(*) FROM sessions WHERE package_id = ?", (package_id,)) or 0
        if locked:
            raise ApiError("conflict", "有会话锁定了这个包的版本，先结束这些会话", detail={"locked_sessions": locked})
        async with self._lock(package_id):
            with self.store.transaction() as conn:
                for table, column in (("versions", "package_id"), ("materials", "package_id"),
                                      ("questions", "package_id"), ("requests", "package_id"),
                                      ("packages", "id")):
                    conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (package_id,))  # NOSONAR(S2077)
            await asyncio.to_thread(self.store.remove_package_files, package_id)
        for key in [k for k in self._parsed if k[0] == package_id]:
            self._parsed.pop(key, None)
        self._ids_asked.pop(package_id, None)
        if self.evaluations is not None:
            self.evaluations.forget_package(package_id)
        if self.data is not None:
            await self.data.drop_package(package_id)
        await self.events.publish(ev.PACKAGE_UPDATED, package_id, {"change": "deleted"})

    def settings_public(self, row: dict[str, Any]) -> dict[str, Any]:
        """``eval`` comes from the evaluation part, which keeps the package's question set."""
        found = self.evaluations.settings_view(row["id"]) if self.evaluations is not None else None
        return {"default_version": row["current_version"], "eval": found or dict(NO_EVAL_SETTINGS)}

    async def put_settings(self, package_id: str, body: dict[str, Any], caller: Caller | None = None) -> dict:
        row = self.need_package(package_id)
        values: dict[str, Any] = {}
        if "default_version" in body:
            version = body.get("default_version")
            if not isinstance(version, str) or self.version_row(package_id, version) is None:
                raise ApiError("bad_request", "default_version 要是这个包已有的版本")
            values["current_version"] = version
        if "eval" in body:
            if self.evaluations is None or caller is None:
                raise ApiError("unavailable", "评测没有接入")
            await self.evaluations.update_settings(package_id, body.get("eval"), caller)
        return self.settings_public(await self._update_package(row, values, "settings"))

    # ---------- answer guide (ontology-package/v1 §8) ----------

    def answer_guide(self, package_id: str) -> dict[str, Any]:
        """The package's answer guide, appended to the instructions of every consumer run."""
        settings = self.need_package(package_id).get("settings") or {}
        guide = settings.get("answer_guide") or {}
        return {"text": guide.get("text", ""), "updated_at": guide.get("updated_at"),
                "updated_by": guide.get("updated_by"), "source": guide.get("source", "manual"),
                "history": list(guide.get("history") or [])[-HISTORY_KEPT:]}

    async def put_answer_guide(self, package_id: str, body: dict[str, Any], caller: Caller | None) -> dict:
        row = self.need_package(package_id)
        instructions = body.get("instructions")
        mode = body.get("mode", "prepend")
        if not isinstance(instructions, str) or mode not in ("prepend", "replace"):
            raise ApiError("bad_request", "要给 instructions（文本）和 mode（prepend 或 replace）")
        task_id = body.get("rsi_task_id")
        current = self.answer_guide(package_id)
        text = instructions.strip() if mode == "replace" else join_guide(instructions, current["text"])
        source = "rsi" if task_id else "manual"
        entry = {"at": self._now(), "source": source, "mode": mode, **({"rsi_task_id": task_id} if task_id else {})}
        guide = {"text": text, "updated_at": entry["at"], "source": source,
                 "updated_by": {"id": caller.user, "name": caller.name} if caller and caller.user else None,
                 "history": [*current["history"], entry][-HISTORY_KEPT:]}
        settings = {**(row.get("settings") or {}), "answer_guide": guide}
        await self._update_package(row, {"settings": settings}, "answer_guide")
        if task_id and self.evaluations is not None:
            self.evaluations.mark_adopted(package_id, str(task_id))
        return self.answer_guide(package_id)

    async def put_access(self, package_id: str, body: dict[str, Any]) -> dict:
        row = self.need_package(package_id)
        updated = await self._update_package(row, {"access": acl.validated(body, row["access"] or {})}, "access")
        return acl.public(updated["access"])

    # ---------- views (API) ----------

    def against_of(self, package_id: str, version: str) -> str | None:
        row = self.need_version(package_id, version)
        if row["parent"] and self.version_row(package_id, row["parent"]):
            return row["parent"]
        return versioning.previous(version, [r["version"] for r in self.version_rows(package_id)])

    async def diff(self, package_id: str, version: str, against: str | None,
                   limit: int = diffs.MAX_CHANGES) -> dict:
        against = against or self.against_of(package_id, version)
        if against is None:
            return {"against": None, "changes": [], "total": 0}
        new = await self.parsed(package_id, version)
        old = await self.parsed(package_id, against)
        return {"against": against, **diffs.diff(old, new, limit)}

    async def entry_detail(self, package_id: str, version: str, entry_id: str) -> dict:
        package = await self.parsed(package_id, version)
        entry = package.by_id.get(entry_id)
        if entry is None:
            raise ApiError("not_found", f"条目 {entry_id} 不存在")
        out = views.entry_base(package, entry)
        resolver = await self.resolver(package_id)
        out["sources"] = [await resolver.item(a["anchor"], a["quote"]) for a in entry.anchors[:views.MAX_SOURCES]]
        mapping = await self.data.mapping(package_id, version) if self.data else None
        summary = await self.data.summary(package_id, version) if self.data else None
        _attach_mapping(out, entry.key, mapping, summary)
        return out

    async def file(self, package_id: str, version: str, path: str) -> tuple[bytes, str | None]:
        package = await self.parsed(package_id, version)
        data = package.files.get(path)
        if data is None:
            raise ApiError("not_found", f"文件 {path} 不存在")
        owner = package.by_path.get(path)
        return data, owner.id if owner else None

    async def lineage(self, package_id: str, version: str, *, filter_: str, source: str | None) -> dict:
        package = await self.parsed(package_id, version)
        sources, links, flows = await self._lineage_sources(package_id, version, package)
        no_prov = [e for e in package.entries if not e.anchors]
        if filter_ == "no_provenance":
            chosen_ids = {e.id for e in no_prov}
        elif source:
            chosen_ids = {link["entry_id"] for link in links if _in_source(link["source_doc"], source, sources)}
        else:
            chosen_ids = {e.id for e in package.entries}
        limit = LINEAGE_PREVIEW if filter_ == "all" and not source else LINEAGE_MAX
        groups = []
        for type_ in TYPES:
            of_type = [e for e in package.entries if e.type == type_ and e.id in chosen_ids]
            groups.append({"type": type_, "count": len(of_type),
                           "entries": [_lineage_entry(e) for e in of_type[:limit]]})
        shown = {item["id"] for group in groups for item in group["entries"]}
        return {
            "filter": filter_, "source": source, "sources": sources, "entries": groups,
            "no_provenance": {"count": len(no_prov), "entries": [_lineage_entry(e) for e in no_prov[:LINEAGE_MAX]]},
            "links": [] if filter_ == "no_provenance" else [lk for lk in links if lk["entry_id"] in shown],
            "flows": [] if filter_ == "no_provenance" else flows,
        }

    async def _lineage_sources(self, package_id: str, version: str, package: ParsedPackage):
        """Source groups (a knowledge base is one group, by ``kb_id``), one item per document, and the links."""
        resolver = await self.resolver(package_id)
        groups: dict[str, dict[str, Any]] = {}
        links: list[dict[str, str]] = []
        paths: dict[str, list[str]] = {}
        for entry in package.entries:
            for anchor in entry.anchors:
                parts = prov.split_anchor(anchor["anchor"])
                if parts and entry.id not in paths.setdefault(parts[0], []):
                    paths[parts[0]].append(entry.id)
        for path in resolver.documents() + [p for p in paths if resolver.material(p) is None]:
            resolved = await resolver.path(path)
            group_id, kind, name = prov.group_of(resolved.doc)
            group = groups.setdefault(group_id, {"id": group_id, "kind": kind, "name": name, "items": []})
            if kind == "kb":
                group["kb_id"] = group.get("kb_id") or resolved.doc.get("kb_id")
            item = prov.doc_item(path, resolved.doc)
            if item["id"] not in {i["id"] for i in group["items"]}:
                group["items"].append(item)
        for path, entry_ids in paths.items():
            item_id = resolver.item_id(path)
            links.extend({"source_doc": item_id, "entry_id": entry_id} for entry_id in entry_ids)
        for group in groups.values():
            group["documents"] = len(group["items"])
        connector_groups, connector_links = await self._connector_sources(package_id, version)
        links += connector_links
        ordered = sorted(groups.values(), key=lambda g: {"kb": 0, "upload": 1}.get(g["kind"], 2)) + connector_groups
        return ordered, links, _flows(ordered, links, package)

    async def _connector_sources(self, package_id: str, version: str):
        if self.data is None:
            return [], []
        summary = await self.data.summary(package_id, version)
        mapping = await self.data.mapping(package_id, version)
        groups, links = [], []
        names = {c.get("id"): c for c in (summary or {}).get("connectors") or [] if isinstance(c, dict)}
        tables: dict[str, list[str]] = {}
        for obj in (mapping or {}).get("objects") or []:
            cid = obj.get("connector_id")
            for table in obj.get("tables") or []:
                item_id = f"table:{cid}:{table.get('name')}"
                tables.setdefault(cid, [])
                if item_id not in tables[cid]:
                    tables[cid].append(item_id)
                links.append({"source_doc": item_id, "entry_id": f"object:{obj.get('key')}"})
        for cid, info in names.items():
            items = [{"id": t, "title": t.split(":", 2)[2], "kind": "table"} for t in tables.get(cid, [])]
            groups.append({"id": f"connector:{cid}", "kind": "connector", "name": info.get("name") or cid,
                           "tables": info.get("tables", len(items)), "items": items})
        return groups, links

    async def lineage_entry(self, package_id: str, version: str, entry_id: str) -> dict:
        package = await self.parsed(package_id, version)
        entry = package.by_id.get(entry_id)
        if entry is None:
            raise ApiError("not_found", f"条目 {entry_id} 不存在")
        resolver = await self.resolver(package_id)
        return {
            "entry": {"id": entry.id, "type": entry.type, "key": entry.key, "title": entry.title, "path": entry.path},
            "summary": entry.summary,
            "sources": [await resolver.item(a["anchor"], a["quote"]) for a in entry.anchors[:views.MAX_SOURCES]],
            "history": await self._history(package_id, version, entry_id),
        }

    async def _history(self, package_id: str, version: str, entry_id: str) -> list[dict[str, str]]:
        target = versioning.parse(version)
        ascending = [v for v in reversed(versioning.descending(r["version"] for r in self.version_rows(package_id)))
                     if versioning.parse(v) <= target]
        history, previous = [], None
        for name in ascending:
            current = await self.parsed(package_id, name)
            note = diffs.entry_note(previous, current, entry_id)
            if note is not None:
                history.append({"version": name, "note": note})
            previous = current
        return history

    async def overview(self, package_id: str, version: str) -> dict:
        row = self.need_package(package_id)
        version_row = self.need_version(package_id, version)
        summary = await self.data.summary(package_id, version) if self.data else None
        version_obj = await self.version_public(version_row, row["current_version"], _mapping_health(summary))
        package = await self.parsed(package_id, version)
        sources, _, _ = await self._lineage_sources(package_id, version, package)
        todos = _todos(package, summary)
        if self.evaluations is not None:
            todos += self.evaluations.todos(package_id, version)
        return {
            "counts": version_obj["counts"], "health": version_obj["health"],
            "todos": todos,
            "usage": self._usage(package_id, version),
            "eval": version_obj["health"]["eval"],
            "diff": await self.diff(package_id, version, None, DIFF_IN_OVERVIEW),
            "sources": [_overview_source(g) for g in sources],
        }

    def _usage(self, package_id: str, version: str) -> dict[str, Any]:
        locked = self.store.all("SELECT agent FROM sessions WHERE package_id = ? AND version = ?",
                                (package_id, version))
        today = self._clock().date()
        days = [today - dt.timedelta(days=6 - i) for i in range(7)]
        since = dt.datetime.combine(days[0], dt.time(), tzinfo=dt.timezone.utc).isoformat(timespec="seconds")
        rows = self.store.all("SELECT at FROM questions WHERE package_id = ? AND version = ? AND at >= ?",
                              (package_id, version, since))
        per_day = dict.fromkeys(days, 0)
        for item in rows:
            day = dt.datetime.fromisoformat(item["at"]).astimezone(dt.timezone.utc).date()
            if day in per_day:
                per_day[day] += 1
        agents: list[str] = []
        for item in locked:
            if item["agent"] not in agents:
                agents.append(item["agent"])
        counts = [per_day[d] for d in days]
        return {"locked_sessions": len(locked), "questions_7d": counts, "questions_7d_total": sum(counts),
                "agents": [{"id": a, "name": AGENT_NAMES.get(a, a)} for a in agents]}

    # ---------- requests ----------

    async def create_request(self, package_id: str, body: dict[str, Any], caller: Caller) -> dict:
        """Queue a request for the package's modeling workspace.

        ``add_provenance`` names an entry; ``eval_fix`` (from an evaluation's optimization) carries the failed
        questions of one attributed root cause, kept in ``detail`` with the request.
        """
        kind, version, entry_id = body.get("kind"), str(body.get("version") or ""), str(body.get("entry_id") or "")
        if kind not in REQUEST_KINDS:
            raise ApiError("bad_request", f"kind 只能取 {', '.join(REQUEST_KINDS)}")
        package = await self.parsed(package_id, version)
        needs_entry = kind in ENTRY_REQUEST_KINDS or bool(entry_id)
        if needs_entry and entry_id not in package.by_id:
            raise ApiError("bad_request", f"条目 {entry_id} 不存在")
        detail = {k: v for k, v in body.items() if k not in ("kind", "version", "entry_id")} or None
        stamp = self._now()
        row = {"id": new_id("req"), "package_id": package_id, "version": version, "kind": kind,
               "entry_id": entry_id, "state": "queued", "created_at": stamp, "updated_at": stamp, "detail": detail,
               "created_by": {"id": caller.user or caller.key, "name": caller.name or caller.user or caller.key}}
        with self.store.transaction() as conn:
            Store.insert(conn, "requests", row)
        await self.events.publish(ev.REQUEST_CREATED, package_id, {"request_id": row["id"], "kind": kind,
                                                                   "version": version, "entry_id": entry_id})
        return {"request_id": row["id"], "state": "queued"}

    # ---------- evaluations ----------

    def _eval_health(self, package_id: str, version: str, parent: str | None) -> dict[str, Any] | None:
        if self.evaluations is None:
            return None
        return self.evaluations.latest_summary(package_id, version, parent)


# ---------- helpers ----------

def _mapping_health(summary: dict[str, Any] | None) -> dict[str, Any] | None:
    attributes = (summary or {}).get("attributes")
    if not isinstance(attributes, dict):
        return None
    return {k: int(attributes.get(k) or 0) for k in ("mapped", "total", "pending", "skipped")}


def _todos(package: ParsedPackage, summary: dict[str, Any] | None) -> list[dict[str, Any]]:
    todos = []
    missing = sum(1 for e in package.entries if not e.anchors)
    if missing:
        todos.append({"kind": "no_provenance", "count": missing, "goto": "lineage"})
    objects = (summary or {}).get("objects") or {}
    unmapped = int(objects.get("total") or 0) - int(objects.get("configured") or 0)
    if unmapped > 0:
        todos.append({"kind": "unmapped_objects", "count": unmapped, "goto": "datasource"})
    pending = int(((summary or {}).get("attributes") or {}).get("pending") or 0)
    if pending:
        todos.append({"kind": "pending_mappings", "count": pending, "goto": "datasource"})
    return todos


def _overview_source(group: dict[str, Any]) -> dict[str, Any]:
    if group["kind"] == "kb":
        return {"kind": "kb", "kb_id": group.get("kb_id"), "name": group["name"], "documents": group["documents"]}
    if group["kind"] == "connector":
        return {"kind": "connector", "connector_id": group["id"].split(":", 1)[1], "name": group["name"],
                "tables": group["tables"]}
    return {"kind": "upload", "name": group["name"], "documents": group["documents"]}


def _lineage_entry(entry) -> dict[str, Any]:
    return {"id": entry.id, "title": entry.title, "sources_count": len(entry.anchors)}


def _in_source(item_id: str, source: str, groups: list[dict[str, Any]]) -> bool:
    if item_id == source:
        return True
    return any(g["id"] == source and any(i["id"] == item_id for i in g["items"]) for g in groups)


def _flows(groups: list[dict[str, Any]], links: list[dict[str, str]], package: ParsedPackage) -> list[dict]:
    group_of = {item["id"]: g["id"] for g in groups for item in g["items"]}
    counts: dict[tuple[str, str], set[str]] = {}
    for link in links:
        entry = package.by_id.get(link["entry_id"])
        group = group_of.get(link["source_doc"])
        if entry is not None and group is not None:
            counts.setdefault((group, entry.type), set()).add(entry.id)
    return [{"source": g, "type": t, "count": len(ids)} for (g, t), ids in counts.items()]


def _attach_mapping(out: dict[str, Any], key: str, mapping: dict[str, Any] | None,
                    summary: dict[str, Any] | None) -> None:
    names = {c.get("id"): c.get("name") for c in (summary or {}).get("connectors") or [] if isinstance(c, dict)}
    found = next((o for o in (mapping or {}).get("objects") or [] if o.get("key") == key), None)
    by_attribute = {a.get("key"): a for a in (found or {}).get("attributes") or [] if isinstance(a, dict)}
    for attribute in out["attributes"]:
        item = by_attribute.get(attribute["key"])
        attribute["mapping"] = None if item is None or found is None else {
            "connector_id": found.get("connector_id"), "connector_name": names.get(found.get("connector_id")),
            "table": item.get("table"), "column": item.get("column"), "status": item.get("status")}
    joins = {(r.get("label"), r.get("target")): r.get("join") for r in (mapping or {}).get("relations") or []
             if isinstance(r, dict) and r.get("source") == key}
    for relation in out["relations"]:
        join = joins.get((relation["label"], relation["target"].split(":", 1)[1]))
        if relation["direction"] == "out" and _complete_join(join):
            relation["join"] = f"{', '.join(join['from'])} → {', '.join(join['to'])}"


def _complete_join(join: Any) -> bool:
    return isinstance(join, dict) and bool(join.get("from")) and bool(join.get("to"))
