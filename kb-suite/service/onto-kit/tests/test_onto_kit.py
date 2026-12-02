# pylint: disable=protected-access
import asyncio
import time

import pytest

from onto_kit.caller import Access
from onto_kit.errors import ApiError
from onto_kit.keys import KeyRing, parse_keys
from onto_kit.sse import EventLog, frame, resume_point
from onto_kit.testing import TokenMinter

CAPS = ("read", "write", "manage")


def _ring(env):
    return KeyRing(parse_keys("plugin=PLUGIN_KEY:read,write;agent=AGENT_KEY:read", CAPS, env))


def _env():
    return {"PLUGIN_KEY": "p-" + "x" * 8, "AGENT_KEY": "a-" + "y" * 8}


def test_parse_keys_rejects_unknown_capability():
    with pytest.raises(ValueError):
        parse_keys("plugin=PLUGIN_KEY:fly", CAPS, _env())


def test_parse_keys_rejects_empty_env():
    with pytest.raises(ValueError):
        parse_keys("plugin=MISSING:read", CAPS, {})


def test_keyring_authenticates_and_rejects():
    env = _env()
    ring = _ring(env)
    assert ring.authenticate(env["AGENT_KEY"]).name == "agent"
    with pytest.raises(ApiError) as err:
        ring.authenticate("nope")
    assert err.value.status == 401


async def test_off_mode_uses_header_user():
    env = _env()
    access = Access(keys=_ring(env))
    caller = await access.caller({"authorization": f"Bearer {env['PLUGIN_KEY']}", "x-user-id": "alice"})
    assert caller.user == "alice"
    assert caller.capabilities == frozenset({"read", "write"})


async def test_required_mode_needs_token_for_required_keys():
    env = _env()
    minter = TokenMinter()
    access = Access(keys=_ring(env), mode="required", verifier=minter.verifier("onto-hub"),
                    required_keys=frozenset({"plugin"}))
    with pytest.raises(ApiError):
        await access.caller({"authorization": f"Bearer {env['PLUGIN_KEY']}"})


async def test_token_scopes_narrow_key_capabilities():
    env = _env()
    minter = TokenMinter()
    access = Access(keys=_ring(env), mode="optional", verifier=minter.verifier("onto-hub"),
                    scope_for={"read": frozenset({"onto:read"}), "write": frozenset({"onto:write"})})
    token = minter.mint(audience="onto-hub", user="bob", scope="onto:read", groups=["ops"])
    caller = await access.caller({"authorization": f"Bearer {env['PLUGIN_KEY']}", "x-delegation-token": token})
    assert caller.user == "bob"
    assert caller.capabilities == frozenset({"read"})
    assert caller.principals() == {"user:bob", "group:ops"}


async def test_wrong_audience_and_expiry_are_rejected():
    minter = TokenMinter()
    verifier = minter.verifier("onto-hub")
    with pytest.raises(ApiError):
        await verifier.verify(minter.mint(audience="kb-gateway"))
    with pytest.raises(ApiError):
        await verifier.verify(minter.mint(audience="onto-hub", now=time.time() - 3600, ttl=60))
    with pytest.raises(ApiError):
        await verifier.verify(minter.mint(audience="onto-hub", typ="JWT"))


async def test_event_log_replays_and_follows():
    log = EventLog()
    await log.append("a", {"n": 1})
    await log.append("b", {"n": 2})
    seen = []

    async def reader():
        async for event in log.follow(1, heartbeat_s=0.05):
            if event is not None:
                seen.append(event.seq)

    task = asyncio.create_task(reader())
    await asyncio.sleep(0.01)
    await log.append("c", {"n": 3})
    await log.close()
    await asyncio.wait_for(task, 1)
    assert seen == [2, 3]
    assert frame(log.events[0]).startswith("id: 1\nevent: a\ndata: ")


def test_resume_point():
    assert resume_point(None, "7") == 7
    assert resume_point(3, "7") == 3
    assert resume_point(None, "x") == 0


async def test_token_exchange_caches_per_user():
    import httpx

    from onto_kit.delegation import Delegation
    from onto_kit.exchange import GRANT_TYPE, TokenExchanger

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        calls.append(form)
        assert form["grant_type"] == GRANT_TYPE.replace(":", "%3A")
        return httpx.Response(200, json={"access_token": f"up-{len(calls)}", "expires_in": 3600})

    import secrets

    exchanger = TokenExchanger("https://auth.example.com/token", "adapter", secrets.token_hex(8), "knowledge-scaffold",
                               transport=httpx.MockTransport(handler))
    alice = Delegation(user="alice", tenant="t", actor="agent:x", token="tok-a")
    first = await exchanger.token_for(alice)
    second = await exchanger.token_for(alice)
    assert first.access_token == second.access_token == "up-1"
    bob = Delegation(user="bob", tenant="t", actor="agent:x", token="tok-b")
    assert (await exchanger.token_for(bob)).access_token == "up-2"
