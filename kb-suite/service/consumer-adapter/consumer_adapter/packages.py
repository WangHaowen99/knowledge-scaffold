"""Package versions, per-user engine workspaces and engine sessions (contract consumer-agent/v1 §4).

One engine workspace per (user, package, version[, shard]). Why not one workspace per user: the consumer
binds a data source per (workspace, ontology) and shares it across the ontology's versions
(``ontology_sources_store.py``), while onto-data serves one profile per version (``<pid>@<ver>``). Two
sessions of one user on two versions of a package would then fight over a single data source. With one
version per workspace:
- the package is imported byte for byte (no id rewriting), and the session locks the only version there;
- each workspace has its own data source with profile ``<pid>@<ver>``;
- the consumer's limit of sessions per user and workspace (``SESSION_MAX_PER_USER_WORKSPACE``, 100;
  older ones are deleted on create) is avoided by opening the next shard before it is reached.
The cost is one import per user and version, and the consumer's limit of workspaces per owner
(``WORKSPACE_MAX_COUNT``, default 50) has to be raised for many versions; hitting it is reported as a
conflict with that hint.

A session without a package (package_id and version both empty) goes to the user's package-less workspace:
nothing imported, no data source, and its runs select no ontology, so the consumer answers from the question
and the context onto-hub sends along.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from .config import DEFAULT_GATEWAY_TOKEN_ENV, Settings
from .engine import EngineClient, EngineError, dir_url, is_web_url, raise_for, seg
from .identity import EngineAuth, with_engine_token
from .relay import secret_digest
from .store import PackageRow, SessionRow, Store, WorkspaceRow

logger = logging.getLogger(__name__)

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_LIMIT_HINT = "上限"
CATALOG_TIMEOUT_S = 10
# the digest of a package-less workspace once it exists in the consumer: nothing imported, nothing to refresh
NO_PACKAGE_DIGEST = "none"


def user_key(caller: Caller) -> tuple[str, str]:
    user = caller.require_user()
    return caller.tenant, user


def workspace_id_for(tenant: str, user: str, package_id: str, version: str, shard: int) -> str:
    """Deterministic, so a lost local store finds its workspaces again in the consumer."""
    raw = "\n".join((tenant, user, package_id, version, str(shard))).encode("utf-8")
    return "kbs-" + hashlib.sha256(raw).hexdigest()[:24]


def evaluation_workspace_id_for(tenant: str, user: str, package_id: str) -> str:
    """Same idea, in its own namespace (``kbs-eval-``): never equal to a session workspace's id."""
    raw = "\n".join((tenant, user, package_id, "evaluation")).encode("utf-8")
    return "kbs-eval-" + hashlib.sha256(raw).hexdigest()[:24]


@dataclass
class Workspaces:
    settings: Settings
    store: Store
    engine: EngineClient
    auth: EngineAuth
    transport: httpx.AsyncBaseTransport | None = None
    _locks: dict[tuple, asyncio.Lock] = field(default_factory=dict)

    # ---- package versions -----------------------------------------------------------------------

    async def put_version(self, caller: Caller, package_id: str, version: str, body: dict[str, Any]) -> dict:
        digest = str(body.get("digest") or "").lower()
        if not _DIGEST.match(digest):
            raise ApiError("bad_request", "digest 要写成 sha256:<64 位十六进制>")
        gateway = body.get("data_gateway") or {}
        token_env = str(gateway.get("token_env") or DEFAULT_GATEWAY_TOKEN_ENV)
        if token_env not in self.settings.gateway_token_envs:
            raise ApiError("bad_request", f"token_env {token_env!r} 不在 CONSUMER_ADAPTER_GATEWAY_TOKEN_ENVS 里")
        gateway_url = str(gateway.get("url") or "").strip()
        profile = str(gateway.get("profile") or f"{package_id}@{version}").strip()
        if not is_web_url(gateway_url):
            raise ApiError("bad_request", "data_gateway.url 要是 http(s) 地址")
        async with self._lock(("package", package_id, version)):
            existing = self.store.package(package_id, version)
            zip_path = existing.zip_path if existing and existing.digest == digest else ""
            if not zip_path or not Path(zip_path).is_file():
                zip_path = await self._download(caller, str(body.get("zip_url") or ""), digest)
            self.store.put_package(PackageRow(package_id, version, digest, zip_path, gateway_url, profile, token_env))
        reply: dict[str, Any] = {"ready": True, "digest": digest}
        if self._can_act_for(caller):
            workspace, _ = await self.ensure(caller, package_id, version, new_session=False)
            reply["data_gateway"] = {"ok": workspace.ds_ok, "message": workspace.ds_message}
        return reply

    def _can_act_for(self, caller: Caller) -> bool:
        if not caller.user:
            return False
        return self.settings.identity == "static" or caller.delegation is not None

    def _hub_headers(self, caller: Caller, url: str) -> dict[str, str]:
        """Credentials go only to onto-hub's own address."""
        if not self.settings.hub_url or not url.startswith(dir_url(self.settings.hub_url)):
            return {}
        headers = {}
        if self.settings.hub_key:
            headers["Authorization"] = f"Bearer {self.settings.hub_key}"
        if caller.delegation is not None and caller.delegation.token:
            headers["X-Delegation-Token"] = caller.delegation.token
        return headers

    async def _download(self, caller: Caller, url: str, digest: str) -> str:
        if not is_web_url(url):
            raise ApiError("bad_request", "zip_url 要是 http(s) 地址")
        target_dir = Path(self.settings.data_dir) / "packages"
        target_dir.mkdir(parents=True, exist_ok=True)
        hexdigest = digest.split(":", 1)[1]
        target = target_dir / f"{hexdigest}.zip"
        partial = target_dir / f".{uuid.uuid4().hex}.part"
        hasher = hashlib.sha256()
        size = 0
        try:
            async with httpx.AsyncClient(timeout=60, trust_env=False, transport=self.transport) as client:
                async with client.stream("GET", url, headers=self._hub_headers(caller, url)) as resp:
                    if resp.status_code >= 400:
                        raise ApiError("unavailable", f"下载包失败（HTTP {resp.status_code}）")
                    with partial.open("wb") as out:
                        async for chunk in resp.aiter_bytes():
                            size += len(chunk)
                            if size > self.settings.max_package_bytes:
                                raise ApiError("payload_too_large", f"包超过 {self.settings.max_package_mb} MB")
                            hasher.update(chunk)
                            out.write(chunk)
            if hasher.hexdigest() != hexdigest:
                raise ApiError("bad_request", "下载的包和 digest 对不上")
            os.replace(partial, target)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "下载包失败：地址不可达") from exc
        finally:
            partial.unlink(missing_ok=True)
        return str(target)

    # ---- workspaces -----------------------------------------------------------------------------

    def _lock(self, key: tuple) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def ensure(self, caller: Caller, package_id: str, version: str, *,
                     new_session: bool) -> tuple[WorkspaceRow, str]:
        """This user's workspace for the version, imported at the latest digest and with its data source set.

        Returns the workspace and a notice ("" when nothing worth telling happened).
        """
        tenant, user = user_key(caller)
        package = self.store.package(package_id, version) if package_id else None
        if package_id and package is None:
            raise ApiError("conflict", f"{package_id}@{version} 还没推送到消费适配服务（PUT /v1/packages/…）")
        notice = ""
        async with self._lock(("workspace", tenant, user, package_id, version)):
            workspace = self.store.current_workspace(tenant, user, package_id, version)
            shard = 0 if workspace is None else workspace.shard
            full = workspace is not None and workspace.live_sessions >= self.settings.sessions_per_workspace
            if new_session and full:
                shard += 1
                notice = (f"消费端每个工作空间最多 {self.settings.sessions_per_workspace} 个会话，"
                          "已为这个版本开了新的工作空间，旧会话保留不动")
                workspace = None
            if workspace is None:
                workspace = self.store.add_workspace(
                    workspace_id=workspace_id_for(tenant, user, package_id, version, shard), tenant=tenant,
                    user=user, package_id=package_id, version=version, shard=shard)
            workspace = await with_engine_token(self.auth, caller,
                                                lambda token: self._prepare(token, workspace, package))
        return workspace, notice

    async def refresh(self, caller: Caller, workspace_id: str) -> WorkspaceRow:
        """Before a run: re-import when onto-hub pushed a new digest for the version (mappings filled in)."""
        workspace = self.store.workspace(workspace_id)
        if workspace is None:
            raise ApiError("not_found", "会话的工作空间不存在")
        package = self.store.package(workspace.package_id, workspace.version)
        if package is None or package.digest == workspace.digest:
            return workspace
        key = ("workspace", workspace.tenant, workspace.user, workspace.package_id, workspace.version)
        async with self._lock(key):
            current = self.store.workspace(workspace_id)
            return await with_engine_token(self.auth, caller, lambda token: self._prepare(token, current, package))

    async def _prepare(self, token: str, workspace: WorkspaceRow, package: PackageRow | None) -> WorkspaceRow:
        if package is None:
            if not workspace.digest:
                await self._create_engine_workspace(token, workspace)
                self.store.set_imported(workspace.workspace_id, digest=NO_PACKAGE_DIGEST, engine_ontology_id="",
                                        engine_version="")
                workspace = self.store.workspace(workspace.workspace_id)
            return workspace
        changed = workspace.digest != package.digest
        if not workspace.digest:
            await self._create_engine_workspace(token, workspace)
        if changed:
            await self._import(token, workspace, package, overwrite=bool(workspace.digest))
            workspace = self.store.workspace(workspace.workspace_id)
        if changed or not workspace.binding_secret_sha:
            await self._configure_data_source(token, workspace, package)
            workspace = self.store.workspace(workspace.workspace_id)
        return workspace

    async def _create_engine_workspace(self, token: str, workspace: WorkspaceRow) -> None:
        suffix = f" #{workspace.shard + 1}" if workspace.shard else ""
        label = f"{workspace.package_id}@{workspace.version}" if workspace.package_id else "无本体包"
        await self._create_named_workspace(token, workspace.workspace_id, f"kb-suite {label}{suffix}",
                                           "kb-suite 消费会话的工作空间（由消费适配服务管理）")

    async def _create_named_workspace(self, token: str, workspace_id: str, name: str, description: str) -> None:
        body = {"id": workspace_id, "name": name, "description": description}
        resp = await self.engine.call("POST", "/agentic/workspaces", token=token, json_body=body, check=False)
        if resp.status_code < 400:
            return
        try:
            detail = str(resp.json().get("detail") or "")
        except (ValueError, AttributeError):
            detail = resp.text
        if resp.status_code == 400 and "已存在" in detail:
            # created before the local store was lost: usable if this identity can reach it
            await self.engine.call("GET", f"/agentic/workspaces/{seg(workspace_id)}", token=token)
            return
        if resp.status_code == 400 and _LIMIT_HINT in detail:
            raise ApiError("conflict", f"消费端里这个用户的工作空间已到上限：{detail}。"
                                       "请调大消费端的 WORKSPACE_MAX_COUNT")
        raise EngineError(resp.status_code, "", detail)

    async def _import(self, token: str, workspace: WorkspaceRow, package: PackageRow, *, overwrite: bool) -> None:
        content = Path(package.zip_path).read_bytes()
        filename = f"{package.package_id}-{package.version}.zip"
        data = {"action": "overwrite_matching"} if overwrite else {}
        resp = await self._post_zip(token, workspace, filename, content, data)
        if resp.status_code == 409 and not overwrite:
            # the version is already there (a lost local store, or a half-finished earlier attempt)
            resp = await self._post_zip(token, workspace, filename, content, {"action": "overwrite_matching"})
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("error") or resp.text
            except (ValueError, AttributeError):
                detail = resp.text
            raise EngineError(resp.status_code, "IMPORT_FAILED", f"导入本体包失败：{detail}")
        body = resp.json()
        engine_version = str(body.get("version") or "")
        if engine_version != package.version:
            logger.warning("package %s: manifest version %s differs from %s", package.package_id, engine_version,
                           package.version)
        self.store.set_imported(workspace.workspace_id, digest=package.digest,
                                engine_ontology_id=str(body.get("ontology_id") or ""), engine_version=engine_version)

    async def _post_zip(self, token: str, workspace: WorkspaceRow, filename: str, content: bytes,
                        data: dict[str, str]) -> httpx.Response:
        files = {"file": (filename, content, "application/zip")}
        return await self.engine.call("POST", "/agentic/ontologies/import-zip", token=token,
                                      workspace=workspace.workspace_id, files=files, data=data, check=False)

    def _data_source_config(self, workspace: WorkspaceRow, package: PackageRow) -> tuple[dict[str, Any], str, str]:
        """(provider config, binding id, binding secret); the secret is "" in direct mode."""
        timeout = self.settings.gateway_timeout_s
        config: dict[str, Any] = {
            "profile": package.profile, "timeout_seconds": timeout, "query_timeout_seconds": timeout,
            "catalog_timeout_seconds": min(timeout, CATALOG_TIMEOUT_S),
            "max_result_rows": self.settings.gateway_max_rows,
        }
        if self.settings.gateway_mode == "direct":
            config["url"] = package.gateway_url
            config["token"] = os.environ.get(package.token_env, "")
            return config, "", ""
        binding_id = workspace.binding_id or secrets.token_hex(16)
        secret = secrets.token_urlsafe(32)
        config["url"] = urljoin(dir_url(self.settings.relay_url), f"relay/{binding_id}/")
        config["token"] = secret
        return config, binding_id, secret

    async def _configure_data_source(self, token: str, workspace: WorkspaceRow, package: PackageRow) -> None:
        config, binding_id, secret = self._data_source_config(workspace, package)
        path = f"/agentic/ontologies/{seg(workspace.engine_ontology_id)}/data-source"
        # the relay must accept the new secret before the consumer tests it
        self.store.set_data_source(workspace.workspace_id, binding_id=binding_id,
                                   binding_secret_sha=secret_digest(secret) if secret else "direct",
                                   ok=False, message="")
        await self.engine.call("PUT", path, token=token, workspace=workspace.workspace_id,
                               json_body={"mode": "direct_provider", "provider": "api_gateway", "config": config})
        result = await self.engine.json("POST", f"{path}/test", token=token, workspace=workspace.workspace_id,
                                        json_body={})
        ok = bool(result.get("success")) if isinstance(result, dict) else False
        message = str(result.get("message") or "") if isinstance(result, dict) else ""
        self.store.set_data_source(workspace.workspace_id, binding_id=binding_id,
                                   binding_secret_sha=secret_digest(secret) if secret else "direct",
                                   ok=ok, message=message)
        if not ok:
            logger.warning("data source test failed for %s: %s", workspace.workspace_id, message[:200])

    # ---- evaluation workspaces -------------------------------------------------------------------

    async def evaluation_workspace(self, caller: Caller, package_id: str) -> str:
        """This user's evaluation workspace for the package: one per user and package, not shared, no sessions.

        The evaluation service imports the package and sets the data source there itself. A workspace that
        disappeared from the consumer is created again under the same id.
        """
        tenant, user = user_key(caller)
        async with self._lock(("evaluation", tenant, user, package_id)):
            workspace_id = self.store.evaluation_workspace(tenant, user, package_id)
            if workspace_id is None:
                workspace_id = evaluation_workspace_id_for(tenant, user, package_id)
            await with_engine_token(self.auth, caller,
                                    lambda token: self._ensure_evaluation_workspace(token, workspace_id, package_id))
            self.store.add_evaluation_workspace(tenant, user, package_id, workspace_id)
        return workspace_id

    async def _ensure_evaluation_workspace(self, token: str, workspace_id: str, package_id: str) -> None:
        path = f"/agentic/workspaces/{seg(workspace_id)}"
        existing = await self.engine.call("GET", path, token=token, check=False)
        if existing.status_code < 400:
            return
        if existing.status_code != 404:
            raise_for(existing)
        await self._create_named_workspace(token, workspace_id, f"kb-suite {package_id} eval",
                                           "kb-suite 评测专用工作空间（由消费适配服务管理，不用于会话）")

    # ---- sessions -------------------------------------------------------------------------------

    async def create_session(self, caller: Caller, package_id: str, version: str, title: str) -> dict[str, Any]:
        if bool(package_id) != bool(version):
            raise ApiError("bad_request", "package_id 和 version 要么都给，要么都不给")
        tenant, user = user_key(caller)
        workspace, notice = await self.ensure(caller, package_id, version, new_session=True)
        body: dict[str, Any] = {}
        if workspace.engine_ontology_id:
            body["selected_ontology_id"] = workspace.engine_ontology_id
        if title:
            body["title"] = title[:200]

        async def create(token: str) -> Any:
            return await self.engine.json("POST", "/agentic/sessions", token=token,
                                          workspace=workspace.workspace_id, json_body=body)

        created = await with_engine_token(self.auth, caller, create)
        engine_session_id = str(created.get("id") or "")
        metadata = created.get("metadata") or {}
        locked = str(metadata.get("selected_ontology_version") or "")
        if not engine_session_id:
            raise ApiError("unavailable", "消费端没有返回会话编号")
        if package_id and locked != workspace.engine_version:
            raise ApiError("conflict", f"消费端会话锁定的版本是 {locked or '（空）'}，不是 {workspace.engine_version}")
        session_id = "cs_" + uuid.uuid4().hex
        self.store.add_session(SessionRow(session_id, tenant, user, package_id, version, workspace.workspace_id,
                                          engine_session_id, title, time.time()))
        self.store.count_session(workspace.workspace_id, 1)
        reply: dict[str, Any] = {"session_id": session_id}
        if notice:
            reply["notice"] = notice
        return reply

    def owned_session(self, caller: Caller, session_id: str) -> SessionRow:
        tenant, user = user_key(caller)
        session = self.store.session(session_id)
        if session is None or (session.tenant, session.user) != (tenant, user):
            raise ApiError("not_found", "会话不存在")
        return session

    async def delete_session(self, caller: Caller, session_id: str) -> None:
        session = self.owned_session(caller, session_id)

        async def delete(token: str) -> None:
            await self.engine.call("DELETE", f"/agentic/sessions/{seg(session.engine_session_id)}", token=token,
                                   workspace=session.workspace_id)

        try:
            await with_engine_token(self.auth, caller, delete)
        except EngineError as exc:
            if exc.engine_status != 404:
                raise
        if self.store.delete_session(session_id):
            self.store.count_session(session.workspace_id, -1)
