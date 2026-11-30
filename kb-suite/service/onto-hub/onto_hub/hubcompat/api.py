"""The Hub's read API over the registry (contract ontology-package/v1 §9.1), for the evaluation service.

The evaluation service only fetches packages from a knowledge-hub; with its Hub address set to
``<onto-hub>/hub-compat`` it reads onto-hub's versions instead. Calls are authorized like the Hub's: the
service token in ``X-Hub-Service-Token`` (``ONTOHUB_HUBCOMPAT_SERVICE_TOKEN``, the evaluation service's
``EVAL_HUB_SERVICE_TOKEN``) and the user's auth-server token (``ONTOHUB_KS_AUTH_JWKS_URL``, ``_ISSUER``,
``_AUDIENCE``). The user is the federated auth-server user turned back into the kb-suite user of the package's
tenant (``ONTOHUB_KS_AUTH_USER_PREFIX``, default ``kbs.``); reading needs at least the ``asker`` role.
Shapes follow knowledge-hub's ``API.md``: pages ``{items, total, offset, limit, next_offset}`` (20 by default,
at most 100), receipts as in ``releases.Releases.receipt``.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any, Callable

import httpx
from fastapi import APIRouter, FastAPI, Query, Request, Response
from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from ..registry import access as acl
from .auth import AuthServerVerifier, kb_suite_user
from .package import Releases

SERVICE_HEADER = "x-hub-service-token"
KINDS = ("release", "evaluation_snapshot")
DEFAULT_LIMIT, MAX_LIMIT = 20, 100

router = APIRouter(prefix="/hub-compat/api", tags=["hub-compat"])


@dataclass
class HubCompat:
    registry: Any
    releases: Releases
    verifier: AuthServerVerifier
    service_token: str
    user_prefix: str

    def check_service(self, request: Request) -> None:
        if not self.service_token:
            raise ApiError("unavailable", "Hub 兼容接口没有配置服务令牌")
        supplied = request.headers.get(SERVICE_HEADER, "")
        if not hmac.compare_digest(supplied.encode(), self.service_token.encode()):
            raise ApiError("auth_required", "要带评测服务的 Hub 服务令牌")

    async def username(self, request: Request) -> str:
        self.check_service(request)
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer ") or not header[7:].strip():
            raise ApiError("auth_required", "要带用户的登录令牌")
        return await self.verifier.subject(header[7:].strip())

    def role(self, username: str, package: dict[str, Any]) -> str | None:
        user = kb_suite_user(username, prefix=self.user_prefix, tenant=package["tenant"])
        if user is None:
            return None
        caller = Caller(key="hub-compat", capabilities=frozenset({"read"}), user=user, tenant=package["tenant"],
                        name=user)
        return acl.role_of(caller, package)

    def readable(self, username: str, package_id: str) -> dict[str, Any]:
        package = self.registry.package_row(package_id)
        if package is None or not acl.allows(self.role(username, package), "read"):
            raise ApiError("not_found", "本体包不存在或无权访问")
        return package

    def latest(self, package_id: str) -> dict[str, Any] | None:
        rows = self.registry.version_rows(package_id)
        return rows[0] if rows else None


def _hub(request: Request) -> HubCompat:
    return request.app.state.hubcompat


def _page(items: list[Any], total: int, offset: int, limit: int) -> dict[str, Any]:
    following = offset + len(items)
    return {"items": items, "total": total, "offset": offset, "limit": limit,
            "next_offset": following if following < total else None}


@router.get("/packages")
async def packages(request: Request, offset: int = Query(0, ge=0),
                   limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)) -> dict[str, Any]:
    hub = _hub(request)
    username = await hub.username(request)
    rows = []
    for package in hub.registry.store.all("SELECT * FROM packages ORDER BY updated_at DESC"):
        latest = hub.latest(package["id"]) if acl.allows(hub.role(username, package), "read") else None
        if latest is not None:
            rows.append((package, latest))
    rows.sort(key=lambda pair: pair[1]["created_at"], reverse=True)
    items = []
    for package, latest in rows[offset:offset + limit]:
        receipt = await hub.releases.receipt(package, latest)
        items.append({**receipt, "latest_release_version": receipt["version"]})
    return _page(items, len(rows), offset, limit)


@router.get("/packages/{ontology_id}")
async def summary(request: Request, ontology_id: str) -> dict[str, Any]:
    hub = _hub(request)
    package = hub.readable(await hub.username(request), ontology_id)
    latest = hub.latest(ontology_id)
    if latest is None:
        raise ApiError("not_found", "本体包还没有版本")
    return await hub.releases.receipt(package, latest)


@router.get("/packages/{ontology_id}/releases")
async def releases(request: Request, ontology_id: str, kind: str = Query("release"), offset: int = Query(0, ge=0),
                   limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)) -> dict[str, Any]:
    if kind not in KINDS:
        raise ApiError("bad_request", f"kind 只能取 {'、'.join(KINDS)}")
    hub = _hub(request)
    package = hub.readable(await hub.username(request), ontology_id)
    # onto-hub has no evaluation snapshots: the evaluation service only publishes them when it maps uploaded data
    rows = hub.registry.version_rows(ontology_id) if kind == "release" else []
    items = [await hub.releases.receipt(package, row) for row in rows[offset:offset + limit]]
    return _page(items, len(rows), offset, limit)


@router.get("/packages/{ontology_id}/releases/{release_id}")
async def release(request: Request, ontology_id: str, release_id: str) -> dict[str, Any]:
    hub = _hub(request)
    package = hub.readable(await hub.username(request), ontology_id)
    return await hub.releases.receipt(package, hub.releases.version_row(ontology_id, release_id))


@router.get("/packages/{ontology_id}/releases/{release_id}/package")
async def download(request: Request, ontology_id: str, release_id: str) -> Response:
    hub = _hub(request)
    hub.readable(await hub.username(request), ontology_id)
    row = hub.releases.version_row(ontology_id, release_id)
    data, digest = await hub.releases.package(ontology_id, row["version"])
    filename = f"{ontology_id}-{row['version']}.zip"
    return Response(data, media_type="application/zip",
                    headers={"X-Package-Digest": digest, "Content-Disposition": f'attachment; filename="{filename}"'})


def install(app: FastAPI, *, registry: Any, settings: Any, clock: Callable[[], float] | None = None,
            transport: httpx.AsyncBaseTransport | None = None) -> Releases:
    """Mount the routes and put ``HubCompat`` on ``app.state.hubcompat``.

    Returns its ``Releases``: the evaluation part asks it what the evaluation service should fetch.
    """
    verifier_options: dict[str, Any] = {"transport": transport}
    if clock is not None:
        verifier_options["clock"] = clock
    verifier = AuthServerVerifier(str(getattr(settings, "ks_auth_jwks_url", "") or ""),
                                  str(getattr(settings, "ks_auth_issuer", "") or ""),
                                  str(getattr(settings, "ks_auth_audience", "") or ""), **verifier_options)
    releases_ = Releases(registry)
    app.state.hubcompat = HubCompat(registry=registry, releases=releases_, verifier=verifier,
                                    service_token=str(getattr(settings, "hubcompat_service_token", "") or ""),
                                    user_prefix=str(getattr(settings, "ks_auth_user_prefix", "") or "kbs."))
    app.include_router(router)
    return releases_

