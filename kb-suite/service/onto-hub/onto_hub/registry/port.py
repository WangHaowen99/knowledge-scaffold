"""The package registry: packages, immutable versions, derived views (contract ontology-package/v1).

``Registry`` implements ``RegistryPort`` (the runs part's view of the registry, see the brief
``interfaces.md`` §1.1) and everything the HTTP API in ``registry/api.py`` needs. Methods named in the
port take no caller and do no permission check; the API checks roles with ``registry.access``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections import OrderedDict
from typing import Any, Callable

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from ..clients.data import DataClient
from ..clients.kbgw import KbgwClient
from . import access as acl
from . import diff as diffs
from . import events as ev
from . import provenance as prov
from . import versioning, views
from .evaluation import EVAL_STATES, MAX_FAILURES, EvaluationPort, clean_failure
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
REQUEST_KINDS = ("add_provenance",)
REQUEST_STATES = ("queued", "running", "done", "failed", "cancelled")
LINEAGE_PREVIEW = 5
LINEAGE_MAX = 200
DIFF_IN_OVERVIEW = 20


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def page(limit: int | None, offset: int | None) -> tuple[int, int]:
    limit = DEFAULT_LIMIT if limit is None else limit
    if limit < 1 or limit > MAX_LIMIT or (offset or 0) < 0:
        raise ApiError("bad_request", f"limit 取 1–{MAX_LIMIT}，offset 不能为负")
    return limit, offset or 0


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
                 evaluation: EvaluationPort | None = None, max_package_bytes: int = 64 * 1024 * 1024,
                 clock: Callable[[], dt.datetime] | None = None) -> None:
        self.store = store
        self.tenant = tenant
        self.data = data
        self.kbgw = kbgw
        self.events = events or ev.EventHub()
        self.evaluation = evaluation
        self.max_package_bytes = max_package_bytes
        self._clock = clock or _utc_now
        self._parsed: OrderedDict[tuple[str, str, str], ParsedPackage] = OrderedDict()
        self._locks: dict[str, asyncio.Lock] = {}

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
                               created_by: dict) -> dict:
        return await self._register(package_id, versioning.RELEASE, zip_bytes, None, origin, created_by)

    async def import_release(self, package_id: str, *, version: str, zip_bytes: bytes, origin: dict,
                             created_by: dict) -> dict:
        """A release that keeps the number it had elsewhere (demo seeding, migrations; not in the API).

        The number must be above every existing version.
        """
        return await self._register(package_id, versioning.RELEASE, zip_bytes, None, origin, created_by, version)

    async def register_revision(self, package_id: str, *, parent: str, origin: dict, created_by: dict,
                                zip_bytes: bytes | None = None) -> dict:
        """A mapping revision of ``parent``: same entries, the next patch number (not in the port)."""
        return await self._register(package_id, versioning.REVISION, zip_bytes, parent, origin, created_by)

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
        item = await self.resolver(package_id).item(anchor)
        return item["doc"] if item["resolvable"] else None

    async def source_item(self, package_id: str, anchor: str, quote: str = "") -> dict:
        """The whole §6 provenance item of an anchor (not in the port)."""
        return await self.resolver(package_id).item(anchor, quote)

    async def remember_material(self, package_id: str, *, path: str, source: dict) -> None:
        self.need_package(package_id)
        parts = prov.split_anchor(f"file:{path}")
        if parts is None:
            raise ApiError("bad_request", f"资料路径不合法：{path!r}")
        values = {"source": prov.clean_source(source or {}), "updated_at": self._now()}
        with self.store.transaction() as conn:
            if not Store.update(conn, "materials", {"package_id": package_id, "path": parts[0]}, values):
                Store.insert(conn, "materials", {"package_id": package_id, "path": parts[0], **values})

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
                        origin: dict, created_by: dict, number: str | None = None) -> dict:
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
            data = await asyncio.to_thread(render_zip, parsed, version)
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

    def resolver(self, package_id: str) -> prov.Resolver:
        rows = self.store.all("SELECT path, source FROM materials WHERE package_id = ?", (package_id,))
        return prov.Resolver(self.kbgw, {r["path"]: r["source"] for r in rows})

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
                                      ("evaluations", "package_id"), ("packages", "id")):
                    conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (package_id,))  # NOSONAR(S2077)
            await asyncio.to_thread(self.store.remove_package_files, package_id)
        for key in [k for k in self._parsed if k[0] == package_id]:
            self._parsed.pop(key, None)
        await self.events.publish(ev.PACKAGE_UPDATED, package_id, {"change": "deleted"})

    def settings_public(self, row: dict[str, Any]) -> dict[str, Any]:
        stored = row["settings"] or {}
        return {"default_version": row["current_version"],
                "eval": stored.get("eval") or {"set_id": None, "cases": 0, "auto_before_publish": False}}

    async def put_settings(self, package_id: str, body: dict[str, Any]) -> dict:
        row = self.need_package(package_id)
        values: dict[str, Any] = {}
        if "default_version" in body:
            version = body.get("default_version")
            if not isinstance(version, str) or self.version_row(package_id, version) is None:
                raise ApiError("bad_request", "default_version 要是这个包已有的版本")
            values["current_version"] = version
        if "eval" in body:
            values["settings"] = {**(row["settings"] or {}), "eval": _eval_settings(body.get("eval"))}
        return self.settings_public(await self._update_package(row, values, "settings"))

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
        resolver = self.resolver(package_id)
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
        resolver = self.resolver(package_id)
        groups: dict[str, dict[str, Any]] = {}
        links: list[dict[str, str]] = []
        paths: dict[str, list[str]] = {}
        for entry in package.entries:
            for anchor in entry.anchors:
                parts = prov.split_anchor(anchor["anchor"])
                if parts and entry.id not in paths.setdefault(parts[0], []):
                    paths[parts[0]].append(entry.id)
        for path in list(resolver.materials) + [p for p in paths if resolver.material(p) is None]:
            resolved = await resolver.path(path)
            group_id, kind, name = prov.group_of(resolved.doc)
            group = groups.setdefault(group_id, {"id": group_id, "kind": kind, "name": name, "items": []})
            if kind == "kb" and resolved.doc.get("kb_id"):
                group["kb_id"] = resolved.doc["kb_id"]
            item = prov.doc_item(path, resolved.doc)
            if item["id"] not in {i["id"] for i in group["items"]}:
                group["items"].append(item)
        for path, entry_ids in paths.items():
            material = resolver.material(path)
            item_id = f"doc:{material[0] if material else path}"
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
        resolver = self.resolver(package_id)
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
        return {
            "counts": version_obj["counts"], "health": version_obj["health"],
            "todos": _todos(package, summary),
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
        kind, version, entry_id = body.get("kind"), str(body.get("version") or ""), str(body.get("entry_id") or "")
        if kind not in REQUEST_KINDS:
            raise ApiError("bad_request", f"kind 只能取 {', '.join(REQUEST_KINDS)}")
        package = await self.parsed(package_id, version)
        if entry_id not in package.by_id:
            raise ApiError("bad_request", f"条目 {entry_id} 不存在")
        stamp = self._now()
        row = {"id": new_id("req"), "package_id": package_id, "version": version, "kind": kind,
               "entry_id": entry_id, "state": "queued", "created_at": stamp, "updated_at": stamp,
               "created_by": {"id": caller.user or caller.key, "name": caller.name or caller.user or caller.key}}
        with self.store.transaction() as conn:
            Store.insert(conn, "requests", row)
        await self.events.publish(ev.REQUEST_CREATED, package_id, {"request_id": row["id"], "kind": kind,
                                                                   "version": version, "entry_id": entry_id})
        return {"request_id": row["id"], "state": "queued"}

    # ---------- evaluations ----------

    def _eval_health(self, package_id: str, version: str, parent: str | None) -> dict[str, Any] | None:
        latest = self._latest_eval(package_id, version)
        if latest is None:
            return None
        before = self._latest_eval(package_id, parent) if parent else None
        return {"score": latest["score"], "cases": latest["cases"], "failed": latest["failed"], "at": latest["at"],
                "previous": before["score"] if before else None}

    def _latest_eval(self, package_id: str, version: str) -> dict[str, Any] | None:
        return self.store.one("SELECT * FROM evaluations WHERE package_id = ? AND version = ? AND state = 'completed'"
                              " ORDER BY at DESC LIMIT 1", (package_id, version))

    def list_evaluations(self, package_id: str, version: str) -> list[dict[str, Any]]:
        rows = self.store.all("SELECT * FROM evaluations WHERE package_id = ? AND version = ? ORDER BY created_at DESC",
                              (package_id, version))
        return [_eval_public(r) for r in rows]

    async def start_evaluation(self, package_id: str, version: str, set_id: str | None, caller: Caller) -> dict:
        self.need_version(package_id, version)
        if self.evaluation is None:
            raise ApiError("unavailable", "评测服务还没有接入")
        set_id = set_id or (self.settings_public(self.need_package(package_id))["eval"].get("set_id"))
        stamp = self._now()
        row = {"id": new_id("ev"), "package_id": package_id, "version": version, "set_id": set_id, "state": "queued",
               "created_at": stamp, "created_by": {"id": caller.user or caller.key}}
        with self.store.transaction() as conn:
            Store.insert(conn, "evaluations", row)
        try:
            await self.evaluation.start(evaluation_id=row["id"], package_id=package_id, version=version,
                                        zip_path=self.zip_path(package_id, version), set_id=set_id)
        except ApiError:
            await self.update_evaluation(row["id"], state="failed")
            raise
        await self.events.publish(ev.EVALUATION_UPDATED, package_id, {"evaluation_id": row["id"], "state": "queued",
                                                                      "version": version})
        return {"id": row["id"], "state": "queued"}

    async def update_evaluation(self, evaluation_id: str, *, state: str, score: float | None = None,
                                cases: int | None = None, passed: int | None = None, partial: int | None = None,
                                failed: int | None = None, at: str | None = None,
                                failures: list[dict] | None = None) -> None:
        """Called by the ``EvaluationPort`` implementation as an evaluation progresses."""
        if state not in EVAL_STATES:
            raise ValueError(f"unknown evaluation state {state!r}")
        row = self.store.one("SELECT * FROM evaluations WHERE id = ?", (evaluation_id,))
        if row is None:
            raise ApiError("not_found", "评测不存在")
        values: dict[str, Any] = {"state": state}
        for name, value in (("score", score), ("cases", cases), ("passed", passed), ("partial", partial),
                            ("failed", failed)):
            if value is not None:
                values[name] = value
        if state == "completed":
            values["at"] = at or self._now()
        if failures is not None:
            values["failures"] = [clean_failure(f) for f in failures[:MAX_FAILURES]]
        with self.store.transaction() as conn:
            Store.update(conn, "evaluations", {"id": evaluation_id}, values)
        await self.events.publish(ev.EVALUATION_UPDATED, row["package_id"],
                                  {"evaluation_id": evaluation_id, "state": state, "version": row["version"]})

    def evaluation_row(self, evaluation_id: str) -> dict[str, Any]:
        row = self.store.one("SELECT * FROM evaluations WHERE id = ?", (evaluation_id,))
        if row is None:
            raise ApiError("not_found", "评测不存在")
        return row

    async def optimize(self, package_id: str, version: str, evaluation_id: str) -> dict:
        row = self.evaluation_row(evaluation_id)
        if row["package_id"] != package_id or row["version"] != version:
            raise ApiError("bad_request", "评测不属于这个包版本")
        optimize = getattr(self.evaluation, "optimize", None)
        if optimize is None:
            raise ApiError("unavailable", "RSI 优化还没有接入")
        return await optimize(package_id=package_id, version=version, evaluation_id=evaluation_id,
                              failures=row["failures"] or [])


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


def _eval_settings(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ApiError("bad_request", "eval 要是对象")
    set_id = raw.get("set_id")
    cases = raw.get("cases", 0)
    if (set_id is not None and not isinstance(set_id, str)) or not isinstance(cases, int):
        raise ApiError("bad_request", "eval.set_id 要是字符串或 null，eval.cases 要是整数")
    return {"set_id": set_id, "cases": cases, "auto_before_publish": bool(raw.get("auto_before_publish"))}


def _eval_public(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "state": row["state"], "score": row["score"], "cases": row["cases"],
            "passed": row["passed"], "partial": row["partial"], "failed": row["failed"], "at": row["at"],
            "set_id": row["set_id"]}
