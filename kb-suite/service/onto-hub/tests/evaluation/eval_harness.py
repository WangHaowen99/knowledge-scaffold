"""Harness of the evaluation tests: onto-hub's evaluation routes on a bare app.

Fakes stand in for the registry, Swarm's token endpoint, auth-server's token exchange, the consumer adapter and the
evaluation service. Every key, token, user and address is synthetic and made at run time; addresses use reserved
example domains.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import httpx
from fastapi import FastAPI
from onto_kit.caller import Access, Caller
from onto_kit.errors import ApiError, install_error_handlers
from onto_kit.keys import KeyRing, parse_keys
from onto_kit.testing import TokenMinter

from fake_eval_service import FakeAuth, FakeEvalService

from onto_hub.evaluation.api import install
from onto_hub.evaluation.config import EvalConfig

START = 1_800_000_000.0
EVAL_HOST, SWARM_HOST, AUTH_HOST, CONSUMER_HOST = ("eval.example.com", "swarm.example.com", "auth.example.com",
                                                   "consumer.example.com")
SCOPES = "onto:read onto:write onto:manage"
CAPABILITIES = ("read", "write", "manage")
SCOPE_FOR = {"read": frozenset({"onto:read"}), "write": frozenset({"onto:write"}),
             "manage": frozenset({"onto:manage"})}
PACKAGE = "pkg_demo00000001"
def release_of(version: str) -> str:
    return version.replace(".", "-")


def served_digest(version: str) -> str:
    return hashlib.sha256(f"{PACKAGE}@{version}".encode()).hexdigest()


class Clock:
    def __init__(self, now: float = START) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def claims_of(token: str) -> dict[str, Any]:
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


class FakeReleases:
    """The Hub-compatible API's view of the registry's versions (onto_hub.hubcompat.package.Releases)."""

    def __init__(self, registry: "FakeRegistry") -> None:
        self.registry = registry

    async def package_ref(self, package_id: str, version: str) -> dict[str, str]:
        if (package_id, version) not in self.registry.versions:
            raise ApiError("not_found", "版本不存在")
        return {"ontology_id": package_id, "release_id": release_of(version), "package_digest": served_digest(version)}


class FakeRegistry:
    def __init__(self, evals: Any = None) -> None:
        self.evals = evals
        self.packages: dict[str, dict[str, Any]] = {PACKAGE: {"id": PACKAGE, "name": "换热站运维本体"}}
        self.versions: dict[tuple[str, str], dict[str, Any]] = {}
        self.roles: dict[tuple[str, str], str] = {}
        self.requests: list[tuple[str, dict[str, Any], str | None]] = []
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def add_version(self, version: str, *, kind: str = "release", parent: str | None = None) -> None:
        origin = {"kind": "modeling" if kind == "release" else "mapping"}
        self.versions[(PACKAGE, version)] = {"version": version, "kind": kind, "parent": parent, "origin": origin}
        if self.evals is not None:
            self.evals.releases.add((PACKAGE, release_of(version)))

    async def get_package(self, package_id: str) -> dict | None:
        return self.packages.get(package_id)

    async def get_version(self, package_id: str, version: str) -> dict | None:
        return self.versions.get((package_id, version))

    async def role_of(self, caller: Caller, package_id: str) -> str | None:
        if package_id not in self.packages:
            return None
        return self.roles.get((package_id, caller.user or ""))

    async def create_request(self, package_id: str, body: dict[str, Any], caller: Caller) -> dict:
        self.requests.append((package_id, body, caller.user))
        return {"request_id": f"req_{len(self.requests):04d}", "state": "queued"}

    async def publish_event(self, type_: str, package_id: str, data: dict | None = None) -> None:
        self.events.append((type_, package_id, data or {}))


@dataclass
class Upstreams:
    """Swarm's token endpoint, auth-server's exchange and the consumer adapter, as one routing transport."""

    clock: Clock
    minter: TokenMinter
    auth: FakeAuth
    eval_app: Any
    client_id: str
    client_secret: str
    consumer_key: str
    access_ttl: float = 900.0
    swarm_calls: list[dict[str, Any]] = field(default_factory=list)
    exchanges: list[str] = field(default_factory=list)
    workspace_calls: list[dict[str, Any]] = field(default_factory=list)

    def transport(self) -> httpx.AsyncBaseTransport:
        mocked = httpx.MockTransport(self.handle)
        asgi = httpx.ASGITransport(app=self.eval_app)

        class Router(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.host == EVAL_HOST:
                    return await asgi.handle_async_request(request)
                return await mocked.handle_async_request(request)

        return Router()

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == SWARM_HOST:
            return self.swarm(request)
        if request.url.host == AUTH_HOST:
            return self.exchange(request)
        if request.url.host == CONSUMER_HOST:
            return self.workspace(request)
        return httpx.Response(404)

    def swarm(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        claims = claims_of(request.headers["authorization"][7:])
        self.swarm_calls.append({"audience": body["audience"], "scope": body["scope"], "from": claims["aud"]})
        now = self.clock()
        if claims["exp"] + 30 < now or claims["gnt"] <= now:
            return httpx.Response(401, json={"error": "expired"})
        if not set(body["scope"].split()) <= set(claims["scope"].split()) | {"ks:act"}:
            return httpx.Response(403, json={"error": "scope"})
        ttl = int(min(600, claims["gnt"] - now))
        token = self.minter.mint(audience=body["audience"], user=claims["sub"], tenant=claims["tenant"],
                                 actor=claims["act"]["sub"], scope=body["scope"], ttl=ttl, now=now, gnt=claims["gnt"])
        return httpx.Response(200, json={"token": token})

    def exchange(self, request: httpx.Request) -> httpx.Response:
        expected = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        if request.headers.get("authorization") != f"Basic {expected}":
            return httpx.Response(401, json={"error": "invalid_client"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        claims = claims_of(form["subject_token"])
        if claims["aud"] != "ks-auth" or "ks:act" not in claims["scope"].split():
            return httpx.Response(400, json={"error": "invalid_grant"})
        lifetime = min(self.access_ttl, claims["gnt"] - self.clock())
        token = self.auth.issue(claims["sub"], lifetime)
        self.exchanges.append(token)
        return httpx.Response(200, json={"access_token": token, "token_type": "Bearer", "expires_in": lifetime})

    def workspace(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {self.consumer_key}":
            return httpx.Response(401)
        claims = claims_of(request.headers["x-delegation-token"])
        package_id = json.loads(request.content)["package_id"]
        self.workspace_calls.append({"user": claims["sub"], "package_id": package_id})
        digest = hashlib.sha256(f"{claims['tenant']}\n{claims['sub']}\n{package_id}".encode()).hexdigest()[:20]
        return httpx.Response(200, json={"workspace_id": f"kbs-eval-{digest}"})


@dataclass
class Harness:
    app: FastAPI
    client: httpx.AsyncClient
    clock: Clock
    minter: TokenMinter
    registry: FakeRegistry
    evals: FakeEvalService
    upstreams: Upstreams
    config: EvalConfig
    service_key: str

    @property
    def service(self):
        return self.app.state.evaluations

    def token(self, user: str, **changes: Any) -> str:
        values = {"audience": "onto-hub", "user": user, "tenant": "tenant-a", "actor": "plugin:kb-onto",
                  "scope": SCOPES, "now": self.clock()}
        values.update(changes)
        return self.minter.mint(**values)

    def headers(self, user: str | None, **changes: Any) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.service_key}"}
        if user is not None:
            headers["X-Delegation-Token"] = self.token(user, **changes)
        return headers

    async def caller(self, user: str, **changes: Any) -> Caller:
        lowered = {k.lower(): v for k, v in self.headers(user, **changes).items()}
        return await self.app.state.access.caller(lowered)

    async def import_set(self, cases: list[dict[str, Any]], user: str = "alice", **extra: Any) -> dict[str, Any]:
        return await self.service.update_settings(PACKAGE, {"import": {"cases": cases}, **extra},
                                                  await self.caller(user))

    async def start(self, version: str, user: str = "alice", **body: Any) -> httpx.Response:
        return await self.client.post(f"/v1/packages/{PACKAGE}/versions/{version}/evaluations", json=body or None,
                                      headers=self.headers(user))

    async def settle(self, evaluation_id: str) -> dict[str, Any]:
        await self.service.wait(evaluation_id)
        return self.service.evaluation(evaluation_id)


def synthetic_case(number: int) -> dict[str, Any]:
    return {"question": f"合成问题 {number}：一次网失水率怎么算？", "reference": f"合成参考答案 {number}"}


def synthetic_cases(count: int) -> list[dict[str, Any]]:
    return [synthetic_case(number) for number in range(1, count + 1)]


async def build(tmp_path) -> Harness:
    clock = Clock()
    minter = TokenMinter()
    auth = FakeAuth(clock)
    evals = FakeEvalService(auth)
    upstreams = Upstreams(clock=clock, minter=minter, auth=auth, eval_app=evals.app, client_id="onto-hub",
                          client_secret=secrets.token_urlsafe(24), consumer_key=secrets.token_urlsafe(24))
    service_key = secrets.token_urlsafe(24)
    keys = KeyRing(parse_keys("plugin=ONTOHUB_PLUGIN_KEY:read,write,manage", CAPABILITIES,
                              {"ONTOHUB_PLUGIN_KEY": service_key}))
    app = FastAPI()
    install_error_handlers(app)
    app.state.access = Access(keys=keys, mode="required", verifier=minter.verifier("onto-hub", clock=clock),
                              required_keys=frozenset({"plugin"}), tenant="tenant-a", scope_for=SCOPE_FOR)
    config = EvalConfig(service_url=f"https://{EVAL_HOST}", gateway_url="https://data.example.com/gateway",
                        gateway_token=secrets.token_urlsafe(24), auth_token_url=f"https://{AUTH_HOST}/token",
                        auth_client_secret=upstreams.client_secret,
                        swarm_token_url=f"https://{SWARM_HOST}/trust/v1/token",
                        consumer_url=f"https://{CONSUMER_HOST}", consumer_key=upstreams.consumer_key,
                        state_dir=str(tmp_path), poll_s=60.0, suggestions_wait_s=3600.0)

    async def sleep(seconds: float) -> None:
        clock.now += seconds
        await asyncio.sleep(0)

    registry = FakeRegistry(evals)
    registry.add_version("1.2.0")
    registry.add_version("1.3.0", parent="1.2.0")
    for user, role in (("alice", "builder"), ("bob", "asker"), ("olga", "owner")):
        registry.roles[(PACKAGE, user)] = role
    install(app, registry=registry, settings=SimpleNamespace(), packages=FakeReleases(registry), config=config,
            transport=upstreams.transport(), clock=clock, sleep=sleep)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://hub.example.com")
    return Harness(app=app, client=client, clock=clock, minter=minter, registry=registry, evals=evals,
                   upstreams=upstreams, config=config, service_key=service_key)


async def close(harness: Harness) -> None:
    await harness.service.aclose()
    await harness.client.aclose()

