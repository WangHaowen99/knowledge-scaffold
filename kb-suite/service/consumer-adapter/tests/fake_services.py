"""The other parties of a consumer run.

onto-data's gateway, Swarm's token endpoint, auth-server's RFC 8693 exchange and onto-hub's package
download. All data is synthetic (the heat-exchange station demo scenario); secrets are generated per run.
"""

from __future__ import annotations

import base64
import hashlib
import io
import secrets
import zipfile
from dataclasses import dataclass, field

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from onto_kit.delegation import Delegation
from onto_kit.errors import ApiError
from onto_kit.testing import TokenMinter

GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"


def make_package(package_id: str, version: str, *, note: str = "") -> bytes:
    """A minimal ontology-package 0.2 zip (manifest, index, one object, one operation, mappings)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.yaml", f"kind: ontology-package\nschema_version: '0.2'\nid: {package_id}\n"
                                          f"name: 换热站运维本体\nversion: '{version}'\n")
        archive.writestr("index.md", "# 换热站运维本体\n" + note)
        archive.writestr("objects/index.md", "- [[补水泵]]\n")
        archive.writestr("objects/补水泵.md", "---\nresource: object\nkey: 补水泵\ntitle: 补水泵\n---\n# 补水泵\n")
        archive.writestr("operations/index.md", "- [[补水量诊断]]\n")
        archive.writestr("operations/补水量诊断.md", "---\nresource: operation\nkey: 补水量诊断\n---\n")
        archive.writestr("mappings/object-data-mappings.json", '{"schema_version": "1.0", "objects": {}}')
    return buffer.getvalue()


def digest_of(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


@dataclass
class FakeGateway:
    """onto-data's api_gateway 1.0 endpoints, recording every query's ``request_id``."""

    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    rows: int = 3
    queries: list[dict] = field(default_factory=list)
    catalogs: list[str] = field(default_factory=list)
    app: FastAPI = field(default_factory=FastAPI)

    def __post_init__(self) -> None:
        app = self.app

        def authorized(request: Request) -> bool:
            return request.headers.get("authorization") == f"Bearer {self.token}"

        @app.get("/v1/health")
        async def health(request: Request):
            if not authorized(request):
                return JSONResponse({"error": {"code": "auth_required"}}, status_code=401)
            return {"ok": True, "protocol_version": "1.0"}

        @app.get("/v1/catalog")
        async def catalog(request: Request, profile: str = ""):
            if not authorized(request):
                return JSONResponse({"error": {"code": "auth_required"}}, status_code=401)
            self.catalogs.append(profile)
            fields = [{"name": "泵编号", "type": "string"}, {"name": "小时补水量", "type": "number"}]
            return {"protocol_version": "1.0", "profile": profile, "revision": "r1", "resources": [{
                "id": "补水泵", "title": "补水泵", "operations": [{
                    "id": "list", "title": "列出补水泵", "output_fields": ["泵编号", "小时补水量"],
                    "input_schema": {"type": "object", "properties": {}, "required": []}, "fields": fields}]}]}

        @app.post("/v1/query")
        async def query(request: Request):
            if not authorized(request):
                return JSONResponse({"error": {"code": "auth_required"}}, status_code=401)
            body = await request.json()
            self.queries.append({**body, "idempotency_key": request.headers.get("idempotency-key")})
            if body.get("catalog_revision") != "r1":
                return JSONResponse({"protocol_version": "1.0", "status": "failed", "request_id": body["request_id"],
                                     "error": {"code": "revision_mismatch", "message": "目录已更新"}},
                                    status_code=409)
            rows = [{"泵编号": f"P-{i:02d}", "小时补水量": 1.5 + i} for i in range(self.rows)]
            return {"protocol_version": "1.0", "status": "succeeded", "request_id": body["request_id"],
                    "data": {"schema": [{"name": "泵编号", "type": "string"}, {"name": "小时补水量", "type": "number"}],
                             "rows": rows},
                    "metadata": {"config_revision": "r1", "row_count": len(rows), "query_id": "q_1"},
                    "page": {"truncated": False, "next_cursor": None}}

    def request_ids(self) -> list[str]:
        return [q["request_id"] for q in self.queries]


@dataclass
class FakeIdentity:
    """Swarm ``POST /trust/v1/token`` + auth-server ``POST /token`` (token exchange) + onto-hub package zips."""

    minter: TokenMinter
    consumer: object
    client_id: str = "consumer-adapter"
    client_secret: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    hub_key: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    packages: dict[tuple[str, str], bytes] = field(default_factory=dict)
    swarm_calls: list[dict] = field(default_factory=list)
    exchange_calls: list[dict] = field(default_factory=list)
    downloads: list[dict] = field(default_factory=list)
    app: FastAPI = field(default_factory=FastAPI)

    def __post_init__(self) -> None:
        app = self.app
        hub_verifier = self.minter.verifier("onto-hub")
        auth_verifier = self.minter.verifier("ks-auth")

        @app.post("/trust/v1/token")
        async def swarm_token(request: Request):
            body = await request.json()
            presented = (request.headers.get("authorization") or "")[7:]
            self.swarm_calls.append({"body": body, "token": presented})
            try:
                grant: Delegation = await hub_verifier.verify(presented)
            except ApiError:
                return JSONResponse({"error": "delegation token refused"}, status_code=401)
            scopes = set(str(body.get("scope") or "").split())
            if not scopes <= grant.scopes:
                return JSONResponse({"error": "an exchange cannot add scopes"}, status_code=403)
            token = self.minter.mint(audience=str(body["audience"]), user=grant.user, tenant=grant.tenant,
                                     actor=grant.actor, scope=" ".join(sorted(scopes)))
            return {"token": token, "expires_at": int(grant.expires_at), "grant_until": int(grant.grant_until),
                    "trace": grant.trace}

        @app.post("/token")
        async def exchange(request: Request):
            form = await request.form()
            basic = (request.headers.get("authorization") or "")[6:]
            client = base64.b64decode(basic).decode() if basic else ""
            self.exchange_calls.append({"form": dict(form), "client": client.split(":")[0]})
            if client != f"{self.client_id}:{self.client_secret}":
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            if form.get("grant_type") != GRANT:
                return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
            try:
                subject = await auth_verifier.verify(str(form.get("subject_token") or ""))
            except ApiError:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            if "ks:act" not in subject.scopes:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            access = self.consumer.issue_token(f"kbs.{subject.tenant}.{subject.user}")
            return {"access_token": access, "issued_token_type": "urn:ietf:params:oauth:token-type:access_token",
                    "token_type": "Bearer", "expires_in": 900}

        @app.get("/hub/v1/packages/{package_id}/versions/{version}/package.zip")
        async def package_zip(package_id: str, version: str, request: Request):
            self.downloads.append({"authorization": request.headers.get("authorization"),
                                   "delegation": request.headers.get("x-delegation-token")})
            if request.headers.get("authorization") != f"Bearer {self.hub_key}":
                return JSONResponse({"error": {"code": "auth_required"}}, status_code=401)
            content = self.packages.get((package_id, version))
            if content is None:
                return JSONResponse({"error": {"code": "not_found"}}, status_code=404)
            return Response(content, media_type="application/zip",
                            headers={"X-Package-Digest": digest_of(content)})
