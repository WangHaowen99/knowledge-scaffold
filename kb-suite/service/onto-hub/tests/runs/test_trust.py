"""The run side with the trust layer on: who calls, for whom, and which token each downstream call carries."""

import base64
import json
import secrets
import time

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from onto_hub.runs.api import install
from onto_hub.runs.http import service_url
from onto_kit.caller import Access
from onto_kit.errors import install_error_handlers
from onto_kit.keys import KeyRing, parse_keys
from onto_kit.testing import TokenMinter

from .conftest import CAPS, CONSUMER_CONTEXT, make_settings, wait_state
from .fakes import HOSTS, FakeRegistry, FakeServices, url

pytestmark = pytest.mark.asyncio

PROVIDER_SCOPE = "onto:read onto:write data:read"


def _claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


@pytest_asyncio.fixture
async def trusted(tmp_path):
    env = {"AGENT_KEY": secrets.token_hex(12), "PLUGIN_KEY": secrets.token_hex(12)}
    ring = KeyRing(parse_keys("agent=AGENT_KEY:read,write;plugin=PLUGIN_KEY:read,write,manage", CAPS, env))
    minter = TokenMinter()
    access = Access(keys=ring, mode="required", verifier=minter.verifier("onto-hub"),
                    required_keys=frozenset({"agent", "plugin"}),
                    scope_for={"read": frozenset({"onto:read"}), "write": frozenset({"onto:write"}),
                               "manage": frozenset({"onto:manage"})})
    fake = FakeServices()
    fake.mapped = True

    def issue(body: dict) -> str:
        return minter.mint(audience=body["audience"], user="alice", scope=body["scope"], actor=body["actor"])

    fake.token_factory = issue
    registry = FakeRegistry(tmp_path)
    app = FastAPI()
    install_error_handlers(app)
    settings = make_settings(fake, access, swarm_token_url=service_url(url("swarm"), "trust", "v1", "token"))
    install(app, registry=registry, settings=settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://hub.example.org") as client:
        yield {"client": client, "fake": fake, "minter": minter, "env": env, "app": app}


def _headers(trusted, token: str | None, key: str = "AGENT_KEY") -> dict:
    headers = {"Authorization": f"Bearer {trusted['env'][key]}"}
    if token:
        headers["X-Delegation-Token"] = token
    return headers


class Shim:
    """Just enough of the ``Hub`` test helper for ``wait_state``."""

    def __init__(self, client, headers):
        self.client = client
        self._headers = headers

    def headers(self, user=None):
        del user
        return self._headers


async def test_downstream_calls_carry_the_right_tokens(trusted):
    client, fake, minter = trusted["client"], trusted["fake"], trusted["minter"]
    token = minter.mint(audience="onto-hub", user="alice", scope=PROVIDER_SCOPE, actor="agent:kb-consumer")
    headers = _headers(trusted, token)
    assert (await client.put("/v1/sessions/s1/context", json={"agent": "consumer", **CONSUMER_CONTEXT},
                             headers=headers)).status_code == 200
    message = {"text": "3 号站昨天的失水率是多少？", "message_id": "m1"}
    body = {"session_id": "s1", "agent": "consumer", "message": message}
    response = await client.post("/v1/runs", json=body, headers=headers)
    assert response.status_code == 201, response.text
    await wait_state(Shim(client, headers), response.json()["run_id"], {"completed"})

    consumer = [r for r in fake.requests if r.url.host == HOSTS["consumer"] and r.url.path.startswith("/v1/sessions")]
    assert consumer and all(r.headers["x-delegation-token"] == token for r in consumer)
    data = [r for r in fake.requests if r.url.host == HOSTS["data"]]
    assert data and all(_claims(r.headers["x-delegation-token"])["aud"] == "onto-data" for r in data)
    assert all("x-user-id" not in r.headers for r in data)
    kbgw = [r for r in fake.requests if r.url.host == HOSTS["kbgw"]]
    assert kbgw and all(_claims(r.headers["x-delegation-token"])["aud"] == "kb-gateway" for r in kbgw)
    asked = [t["body"] for t in fake.tokens_issued]
    assert {(a["audience"], a["scope"]) for a in asked} == {("onto-data", "data:read"), ("kb-gateway", "kb:read")}
    assert all(t["auth"] == f"Bearer {token}" for t in fake.tokens_issued)
    assert all(a["actor"] == "agent:kb-consumer" for a in asked)


async def test_required_mode_and_scopes(trusted):
    client, minter = trusted["client"], trusted["minter"]
    body = {"session_id": "s2", "agent": "consumer", "message": {"text": "问题", "message_id": "m1"}}
    assert (await client.post("/v1/runs", json=body, headers=_headers(trusted, None))).status_code == 401
    read_only = minter.mint(audience="onto-hub", user="alice", scope="onto:read", actor="agent:kb-modeling")
    modeling = {**body, "agent": "modeling", "session_id": "s3"}
    response = await client.post("/v1/runs", json=modeling, headers=_headers(trusted, read_only))
    assert response.status_code == 403
    wrong_audience = minter.mint(audience="kb-gateway", user="alice", scope=PROVIDER_SCOPE)
    response = await client.post("/v1/runs", json=body, headers=_headers(trusted, wrong_audience))
    assert response.status_code == 401
    expired = minter.mint(audience="onto-hub", user="alice", scope=PROVIDER_SCOPE, now=time.time() - 3600, ttl=60)
    assert (await client.get("/v1/agents", headers=_headers(trusted, expired))).status_code == 401
    # a tenant role from the token makes the admin
    admin = minter.mint(audience="onto-hub", user="root", scope="onto:read onto:manage", roles=["onto-admin"])
    response = await client.put("/v1/agents/kb-modeling", json={"enabled": False},
                                headers=_headers(trusted, admin, "PLUGIN_KEY"))
    assert response.status_code == 200 and response.json()["enabled"] is False
    plain = minter.mint(audience="onto-hub", user="bob", scope="onto:read onto:manage")
    response = await client.put("/v1/agents/kb-modeling", json={"enabled": True},
                                headers=_headers(trusted, plain, "PLUGIN_KEY"))
    assert response.status_code == 403
