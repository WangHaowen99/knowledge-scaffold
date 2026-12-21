"""Integration tests against a prepared enterprise Identity Center and a loopback IdP."""
import asyncio
import importlib.util
import json
import logging
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("identity_center")
import httpx
import pytest_asyncio
import uvicorn
from fastapi import HTTPException
from identity_center.routers import auth_routers, federation_routers
from identity_center.core.federation import IdentityFederationService
from identity_center.core.federation.oauth_userinfo import UserInfoConfig, UserInfoProvider
from identity_center.infrastructure.config import Settings
from identity_center.routers.knowledge_members import MembershipQuery, check_membership
from starlette.requests import Request
from starlette.responses import Response
from identity_center.models.table_init import init_all_tables
from identity_center.security.jwt_keys import load_signing_key
from identity_center.security.tokens import decode_access_token
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from openjiuwen_runtime.service import FederationError


def load_fixture(name):
    source = Path(__file__).resolve().parents[1] / "federation" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo_idp = load_fixture("demo_idp")
lite_login = load_fixture("lite_login")
EMPLOYEES = {name: secrets.token_urlsafe(24) for name in demo_idp.PEOPLE}
# Literal suffixes of the two synthetic UUIDs, independent of the connector's mapping code.
INTRANET_IDS = {"owner": "b3duZXI", "reader": "cmVhZGVy"}
HTTP_WORKBENCH = "http://desk.example.org:9012"  # NOSONAR(S5332) Synthetic ASGI origin, no external requests.
HTTP_CALLBACK = f"{HTTP_WORKBENCH}/idp/v1/auth/federation/profile/callback"
HTTPS_CALLBACK = "https://desk.example.org/idp/v1/auth/federation/profile/callback"


def wizard_config(tmp_path, monkeypatch, registration, options):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import employee

    workbench = registration["redirect_uri"].split("/idp/")[0]
    upstream = "https://sso.example.net"
    answers = [workbench, f"{upstream}{demo_idp.BASE}", registration["client_id"],
               options["wizard_group"], "", f"{upstream}/logout"]
    settings_dir = tmp_path / "deploy"
    with patch.dict(os.environ), patch.object(sys.stdin, "isatty", return_value=True), \
            patch("builtins.input", side_effect=answers), \
            patch.object(employee.getpass, "getpass", return_value=registration["client_secret"]):
        os.environ.pop(employee.MODE, None)
        os.environ.pop("WORK_ORIGIN", None)
        employee.configure(settings_dir, "configure-login", logging.getLogger(__name__))
        path = settings_dir / "federation/connections.json"
        if "handoff_access_token" in options:
            # Simulate an explicit operator override. Leave the default case untouched.
            config = json.loads(path.read_text(encoding="utf-8"))
            config["connections"][0]["handoff_access_token"] = options["handoff_access_token"]
            path.write_text(json.dumps(config), encoding="utf-8")
        entry = employee.preflight(settings_dir)
        assert entry["redirect_uri"] == registration["redirect_uri"]
        assert entry["handoff_access_token"] is options.get("handoff_access_token", False)
        assert entry["subject_field"] == "uuid"
        assert entry["subject_prefix"] == "uuid~"
        assert not employee.demonstration()

    # Substitute only the directory origin. Keep the generated paths, callback and mappings.
    loopback = registration["issuer"].removesuffix(demo_idp.BASE)
    path.write_text(path.read_text(encoding="utf-8").replace(upstream, loopback), encoding="utf-8")
    return path


@pytest_asyncio.fixture
async def provider(tmp_path, request, monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        options = getattr(request, "param", {})
        single = options.get("single", False)
        intranet = options.get("intranet", False)
        config = demo_idp.connections(sock.getsockname()[1], 49012, include_oidc=not single,
                                      intranet_profile=intranet,
                                      handoff_access_token=options.get("handoff_access_token", True))
        if "redirect_uri" in options:
            config["connections"][-1]["redirect_uri"] = options["redirect_uri"]
        server = uvicorn.Server(uvicorn.Config(
            demo_idp.create_app(config, EMPLOYEES, intranet_profile=intranet), log_config=None,
            access_log=False, lifespan="off"
        ))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(0.02)
            assert server.started
            # Separate the client's field mappings from the simulated directory.
            for key in ("pkce", "userinfo_auth"):
                if key in options:
                    config["connections"][-1][key] = options[key]
            if "wizard_group" in options:
                path = wizard_config(tmp_path, monkeypatch, config["connections"][-1], options)
            else:
                client = json.loads(json.dumps(config))
                overrides = {k: v for k, v in options.items() if k not in ("single", "intranet", "omit_handoff")}
                client["connections"][-1].update(overrides)
                if options.get("omit_handoff"):
                    client["connections"][-1].pop("handoff_access_token")
                path = tmp_path / "connections.json"
                path.write_text(json.dumps(client))
            settings = Settings(_env_file=None, IDENTITY_FEDERATION_CONFIG_FILE=str(path),
                                IDENTITY_FEDERATION_DEMO_ENABLED=False, IDENTITY_FEDERATION_ONLY=single)
            handler = SQLiteHandler(str(tmp_path / "identity.db"))
            await handler.init_database()
            await handler.connect()
            try:
                await init_all_tables(handler)
                await load_signing_key(handler)
                service = await IdentityFederationService.create(handler, settings)
                try:
                    yield service, handler
                finally:
                    await service.close()
            finally:
                await handler.disconnect()
        finally:
            server.should_exit = True
            await task


async def authorize(service, source, person, binding):
    url = await service.begin_login(source, "/auth", browser_binding=binding)
    async with httpx.AsyncClient(trust_env=False) as http:
        assert (await http.get(url)).status_code == 200
        data = ({"action": "cancel"} if person == "cancel"
                else {"username": person, "password": EMPLOYEES[person]})
        response = await http.post(url, data=data)
    assert response.status_code == 303
    return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}


async def login_result(service, source, person):
    binding = secrets.token_urlsafe(40)
    fields = await authorize(service, source, person, binding)
    with pytest.raises(FederationError):
        await service.complete_callback(source, fields, browser_binding=secrets.token_urlsafe(40))
    target, principal = await service.complete_callback(source, fields, browser_binding=binding)
    with pytest.raises(FederationError):
        await service.complete_callback(source, fields, browser_binding=binding)
    query = parse_qs(urlsplit(target).query)
    assert list(query) == ["federation_code"]
    code, = query["federation_code"]
    assert await service.exchange_code(code) == "invalid_federation_code"
    result = await service.exchange_code(code, browser_binding=binding)
    assert decode_access_token(result["access_token"])["sub"] == principal.user_id
    assert await service.exchange_code(code, browser_binding=binding) == "invalid_federation_code"
    return principal.user_id, result


async def login(service, source, person):
    user_id, result = await login_result(service, source, person)
    if source == "oidc":
        assert "federation" not in result
    else:
        assert result["federation"]["user_id"] == user_id
        assert result["federation"]["connection_id"] == source
    return user_id


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "handoff_access_token": False}], indirect=True)
async def test_disabled_handoff_only_returns_platform_session(provider):
    uid, result = await login_result(provider[0], "profile", "reader")
    assert uid == demo_idp.SUBJECTS["reader"]
    assert "federation" not in result and "federation_expires_at" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [
    {"single": True, "handoff_access_token": True},
    {"single": True, "handoff_access_token": True, "userinfo_auth": "bearer", "pkce": True,
     "user_id_strategy": "generated"},
], indirect=True)
async def test_oauth_handoff_is_bound_to_resolved_user(provider, monkeypatch):
    service, handler = provider
    original = UserInfoProvider._json
    upstream = {}

    async def response(self, method, url, **kwargs):
        result = await original(self, method, url, **kwargs)
        if method == "POST":
            upstream.update(result, refresh_token=secrets.token_urlsafe(16), expires_in="60")
            return upstream
        return result

    monkeypatch.setattr(UserInfoProvider, "_json", response)
    binding = secrets.token_urlsafe(40)
    fields = await authorize(service, "profile", "reader", binding)
    start = int(time.time())
    target, principal = await service.complete_callback("profile", fields, browser_binding=binding)
    query = parse_qs(urlsplit(target).query)
    assert list(query) == ["federation_code"]
    rows = await handler.list_records("federation_login_code", {})
    saved = json.dumps(rows[0].data)
    employee_access = upstream.get("access_token")
    employee_refresh = upstream.get("refresh_token")
    assert employee_access and employee_refresh
    assert employee_access not in saved and employee_refresh not in saved
    result = await service.exchange_code(query["federation_code"][0], browser_binding=binding)
    handoff = result["federation"]
    assert set(handoff) == {"access_token", "token_type", "user_id", "connection_id"}
    assert handoff["user_id"] == principal.user_id == decode_access_token(result["access_token"])["sub"]
    assert handoff["connection_id"] == "profile"
    assert "Bearer" == handoff["token_type"]
    assert secrets.compare_digest(handoff["access_token"], employee_access)
    assert not secrets.compare_digest(handoff["access_token"], result["access_token"])
    assert start + 60 <= result["federation_expires_at"] <= int(time.time()) + 60
    assert employee_refresh not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "handoff_access_token": True}], indirect=True)
async def test_access_token_without_provider_lifetime(provider, monkeypatch):
    original = UserInfoProvider._json

    async def response(self, method, url, **kwargs):
        result = await original(self, method, url, **kwargs)
        if method == "POST":
            result.pop("expires_in")
        return result

    monkeypatch.setattr(UserInfoProvider, "_json", response)
    uid, result = await login_result(provider[0], "profile", "reader")
    assert result["federation"]["user_id"] == uid
    assert "federation_expires_at" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "handoff_access_token": True}], indirect=True)
async def test_reject_oversized_handoff_before_userinfo(provider, monkeypatch):
    async def response(self, method, url, **kwargs):
        assert method == "POST"
        return {"access_token": secrets.token_urlsafe(4096)}

    monkeypatch.setattr(UserInfoProvider, "_json", response)
    with pytest.raises(FederationError, match="header limit"):
        await login_result(provider[0], "profile", "reader")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "handoff_access_token": True}], indirect=True)
@pytest.mark.parametrize("lifetime", [0, -1, "invalid", None, True])
async def test_reject_invalid_handoff_lifetime(provider, monkeypatch, lifetime):
    service, handler = provider

    async def invalid(self, method, url, **kwargs):
        assert method == "POST"
        return {"access_token": secrets.token_urlsafe(24), "expires_in": lifetime}

    monkeypatch.setattr(UserInfoProvider, "_json", invalid)
    with pytest.raises(FederationError, match="lifetime"):
        await login_result(service, "profile", "owner")
    assert not await handler.list_records("identity_user", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "handoff_access_token": True}], indirect=True)
@pytest.mark.parametrize("as_string", [False, True])
async def test_handoff_lifetime_as_epoch_milliseconds(provider, monkeypatch, as_string):
    """Some providers report expires_in as an absolute epoch-millisecond expiry."""
    expires_at = int(time.time()) + 1800
    milliseconds = expires_at * 1000 + 127
    original = UserInfoProvider._json

    async def timestamped(self, method, url, **kwargs):
        result = await original(self, method, url, **kwargs)
        if method == "POST":
            result["expires_in"] = str(milliseconds) if as_string else milliseconds
        return result

    monkeypatch.setattr(UserInfoProvider, "_json", timestamped)
    uid, result = await login_result(provider[0], "profile", "reader")
    assert result["federation"]["user_id"] == uid
    assert result["federation_expires_at"] == expires_at


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "intranet": True}], indirect=True)
async def test_intranet_profile_maps_uuid_suffix(provider, monkeypatch):
    service, handler = provider
    owner = await login(service, "profile", "owner")
    assert owner == INTRANET_IDS["owner"]
    monkeypatch.setitem(demo_idp.GLOBAL_SUBJECTS, "owner", "000000")
    assert await login(service, "profile", "owner") == owner
    assert await login(service, "profile", "reader") == INTRANET_IDS["reader"]
    bindings = await handler.list_records("federated_identity", {"connection_id": "profile"})
    expected = sorted((uid, uid) for uid in INTRANET_IDS.values())
    assert sorted((row.external_subject, row.user_id) for row in bindings) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "intranet": True}], indirect=True)
@pytest.mark.parametrize("suffix", ["0", "00Aa_B-7", "X" * 64])
async def test_intranet_profile_keeps_suffix_exactly(provider, monkeypatch, suffix):
    monkeypatch.setitem(demo_idp.INTRANET_UUIDS, "owner", "uuid~" + suffix)
    assert await login(provider[0], "profile", "owner") == suffix


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "intranet": True}], indirect=True)
@pytest.mark.parametrize("bad", [
    None, 123, "", "uuid~", "owner", "UUID~owner", "other~owner", "uuid~uuid~owner",
    "uuid~nested~id", " uuid~owner", "uuid~ owner", "uuid~owner ", "uuid~bad/id", "uuid~" + "x" * 65,
])
async def test_intranet_profile_bad_uuid_never_falls_back_to_global_id(provider, monkeypatch, bad):
    service, handler = provider
    monkeypatch.setitem(demo_idp.INTRANET_UUIDS, "owner", bad)
    with pytest.raises(FederationError):
        await login(service, "profile", "owner")
    assert not await handler.list_records("identity_user", {})
    assert not await handler.list_records("federated_identity", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [
    {"single": True, "intranet": True, "subject_field": "globalUserID", "subject_prefix": None},
], indirect=True)
async def test_intranet_profile_explicit_numeric_mapping(provider):
    assert await login(provider[0], "profile", "owner") == demo_idp.GLOBAL_SUBJECTS["owner"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "intranet": True, "subject_prefix": None}], indirect=True)
async def test_intranet_profile_without_prefix_rule_validates_raw_subject(provider):
    """Only connections explicitly requesting prefix removal transform the field."""
    service, handler = provider
    with pytest.raises(FederationError, match="platform user ID"):
        await login_result(service, "profile", "owner")
    assert not await handler.list_records("identity_user", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "intranet": True, "handoff_access_token": True}], indirect=True)
async def test_intranet_profile_handoff_epoch_milliseconds(provider):
    """An intranet-style handoff survives the epoch-millisecond expiry end to end."""
    start = int(time.time())
    uid, result = await login_result(provider[0], "profile", "reader")
    assert result["federation"]["user_id"] == uid == INTRANET_IDS["reader"]
    assert start + 1800 <= result["federation_expires_at"] <= int(time.time()) + 1800


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "intranet": True, "handoff_access_token": True}], indirect=True)
async def test_intranet_profile_directory_honors_announced_lifetime(provider, monkeypatch):
    """Advance only the loopback directory's clock, never the event loop's clock."""
    service, _ = provider
    clock = SimpleNamespace(time=time.time, monotonic=Mock(return_value=0))
    monkeypatch.setattr(demo_idp, "time", clock)
    _, result = await login_result(service, "profile", "owner")
    cfg = service.employee_oauth
    params = {"client_id": cfg.client_id, "scope": cfg.scope, "access_token": result["federation"]["access_token"]}
    async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
        for elapsed, expected in ((61, 200), (1799, 200), (1801, 400)):
            clock.monotonic.return_value = elapsed
            request = httpx.Request("GET", cfg.userinfo_endpoint, params=params)
            response = await transport.handle_async_request(request)
            await response.aread()
            assert response.status_code == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,org", [
    ({"single": True, "intranet": True, "wizard_group": "", "handoff_access_token": True,
      "redirect_uri": HTTP_CALLBACK.replace("/profile/", "/staff/")}, "workswarm"),
    ({"single": True, "intranet": True, "wizard_group": "org_b", "handoff_access_token": True,
      "redirect_uri": HTTPS_CALLBACK.replace("/profile/", "/staff/")}, "org_b"),
], indirect=["provider"], ids=["http-default-org", "https-selected-org"])
async def test_intranet_wizard_login_and_knowledge_membership(provider, org):
    """Exercise the CLI-generated employee connection with the independent loopback directory."""
    service, handler = provider
    for person in ("owner", "reader", "owner"):
        assert await login(service, "staff", person) == INTRANET_IDS[person]
    ids = list(INTRANET_IDS.values())
    users = await handler.list_records("identity_user", {})
    assert len(users) == 2 and not any(user.is_admin for user in users)
    request = Request({"type": "http", "headers": []})
    for group, expected in ((org, ids), ("other_org", [])):
        query = MembershipQuery(group_id=group, user_ids=ids + list(demo_idp.GLOBAL_SUBJECTS.values()))
        members = await check_membership(query, request, Response(), handler)
        assert sorted(u["user_id"] for u in members["users"]) == sorted(expected)


@pytest.mark.asyncio
async def test_both_sources_and_stable_local_members(provider):
    service, handler = provider
    users = set()
    for source in ("oidc", "profile"):
        owner = await login(service, source, "owner")
        if source == "profile":
            assert owner == demo_idp.SUBJECTS["owner"]
        else:
            assert owner.startswith("fuser_")
        assert await login(service, source, "owner") == owner
        users.update([owner, await login(service, source, "reader")])
    assert len(users) == 4
    for uid in users:
        user = await handler.get("identity_user", {"user_id": uid})
        assert not user.is_admin
        assert await handler.list_records("identity_user_org_membership", {"user_id": uid, "group_id": "org_a"})


@pytest.mark.asyncio
async def test_member_labels_are_scoped_and_opt_in(provider):
    service, handler = provider
    uid = await login(service, "profile", "reader")
    assert uid == demo_idp.SUBJECTS["reader"]

    async def members(group, labels=True):
        headers = [(b"x-knowledge-member-labels", b"1")] if labels else []
        request = Request({"type": "http", "headers": headers})
        result = await check_membership(MembershipQuery(group_id=group, user_ids=[uid]), request,
                                        Response(), handler)
        return result["users"]

    assert await members("org_a", False) == [{"user_id": uid, "status": "active"}]
    assert (await members("org_a"))[0]["display_name"] == "OAuth · 示例乙"
    assert not await members("org_b")
    await handler.update("identity_user", {"user_id": uid}, {"status": "disabled"})
    assert not await members("org_a")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"userinfo_auth": "bearer", "pkce": True,
                                       "user_id_strategy": "generated"}], indirect=True)
async def test_bearer_and_pkce(provider):
    assert (await login(provider[0], "profile", "reader")).startswith("fuser_")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"expected_tenant": "elsewhere"}, {"subject_field": "missing"}], indirect=True)
async def test_profile_must_have_stable_id_in_mapped_tenant(provider):
    service, handler = provider
    binding = secrets.token_urlsafe(40)
    fields = await authorize(service, "profile", "owner", binding)
    with pytest.raises(FederationError):
        await service.complete_callback("profile", fields, browser_binding=binding)
    assert not await handler.list_records("identity_user", {})


@pytest.mark.asyncio
async def test_cancellation(provider):
    service, _ = provider
    binding = secrets.token_urlsafe(40)
    fields = await authorize(service, "profile", "cancel", binding)
    with pytest.raises(FederationError):
        await service.complete_callback("profile", fields, browser_binding=binding)


def test_oauth_is_the_only_demo_connection():
    config = demo_idp.connections(49100, 49012)
    client, = config["connections"]
    assert client["provider_type"] == "oauth2_userinfo"
    assert client["user_id_strategy"] == "external_subject"
    assert client.pop("handoff_access_token") is False
    assert demo_idp.matches_demo(config, 49100, 49012)
    assert UserInfoConfig.model_validate(client).handoff_access_token is False
    enabled = demo_idp.connections(49100, 49012, handoff_access_token=True)["connections"][0]
    assert UserInfoConfig.model_validate(enabled).handoff_access_token is True
    assert not any(route.path.startswith("/oidc") for route in demo_idp.create_app(config, EMPLOYEES).routes)
    client.pop("user_id_strategy")
    assert UserInfoConfig.model_validate(client).user_id_strategy == "generated"


def test_lite_hook_reversible(tmp_path):
    entry = tmp_path / "index.html"
    original = "<head></head><body></body>"
    entry.write_text(original)
    lite_login.render(entry, True)
    lite_login.render(entry, True)
    assert entry.read_text().count("__JIUWEN_LOGIN_ENTRY_URL__") == 1
    lite_login.render(entry, False)
    assert entry.read_text() == original


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [
    {"single": True},
    {"single": True, "redirect_uri": HTTP_CALLBACK},
    {"single": True, "redirect_uri": HTTPS_CALLBACK},
], indirect=True)
async def test_employee_entry_password_and_logout(provider):
    service, handler = provider
    app = SimpleNamespace(state=SimpleNamespace(federation_service=service))

    def entry(cookie="", surface="user"):
        return Request({"type": "http", "app": app, "headers": [
            (b"x-jiuwen-web-surface", surface.encode()), (b"cookie", cookie.encode()),
        ]})

    with pytest.raises(HTTPException):
        await federation_routers.employee_entry(entry(surface="manager"), service)
    start = await federation_routers.employee_entry(entry(), service)
    url = start.headers["location"]
    assert start.status_code == 303 and url.startswith(service.employee_oauth.authorization_endpoint + "?")
    assert service.browser_cookie_name in start.headers["set-cookie"]
    callback = urlsplit(service.employee_oauth.redirect_uri)
    assert ("Secure" in start.headers["set-cookie"]) == (callback.scheme == "https")
    async with httpx.AsyncClient(trust_env=False) as browser:
        page = await browser.get(url)
        assert 'type="password"' in page.text and 'name="person"' not in page.text
        for invalid in ({"person": "owner"}, {"username": "owner", "password": EMPLOYEES["reader"]}):
            wrong = await browser.post(url, data=invalid)
            assert wrong.status_code == 401 and "location" not in wrong.headers
        signed_in = await browser.post(url, data={"username": "owner", "password": EMPLOYEES["owner"]})
        assert signed_in.status_code == 303
        assert signed_in.headers["location"].split("?", 1)[0] == service.employee_oauth.redirect_uri
        assert (await browser.get(url)).status_code == 303
        local = Response()
        await auth_routers.logout(SimpleNamespace(refresh_token=""), handler, entry(), local)
        cookie = local.headers["set-cookie"].split(";", 1)[0]
        outbound = await federation_routers.employee_entry(entry(cookie), service)
        assert "Max-Age=0" in outbound.headers["set-cookie"]
        assert outbound.headers["location"].startswith(service.employee_oauth.logout_endpoint + "?redirect=")
        returned = await browser.get(outbound.headers["location"])
        assert returned.headers["location"] == f"{callback.scheme}://{callback.netloc}/"
        next_login = await federation_routers.employee_entry(entry(), service)
        assert (await browser.get(next_login.headers["location"])).status_code == 200
        manager = Response()
        await auth_routers.logout(SimpleNamespace(refresh_token=""), handler, entry(surface="manager"), manager)
        assert "set-cookie" not in manager.headers


@pytest.mark.asyncio
async def test_federation_only_blocks_employee_password_but_keeps_manager(provider, monkeypatch):
    service, handler = provider
    service.federation_only = True
    app = SimpleNamespace(state=SimpleNamespace(federation_service=service))
    form = SimpleNamespace(username="sample", password=secrets.token_urlsafe(16))
    calls = []

    async def login(self, username, password, *, surface):
        calls.append(surface)
        return "bad_credentials"

    monkeypatch.setattr(auth_routers.IdentityAuthService, "login", login)
    for surface in ("user", "manager"):
        request = Request({"type": "http", "app": app, "headers": [(b"x-jiuwen-web-surface", surface.encode())]})
        with pytest.raises(HTTPException) as error:
            await auth_routers.token(form, handler, request)
        assert error.value.status_code == (403 if surface == "user" else 401)
    assert calls == ["manager"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "invalid/id", "x" * 65, " padded ", 123])
async def test_bad_direct_id_never_falls_back_to_generated_id(provider, monkeypatch, bad):
    service, handler = provider
    monkeypatch.setitem(demo_idp.SUBJECTS, "reader", bad)
    with pytest.raises(FederationError):
        await login(service, "profile", "reader")
    assert not await handler.list_records("identity_user", {})


@pytest.mark.asyncio
async def test_taken_user_id_never_links_automatically(provider, monkeypatch):
    service, handler = provider
    existing = await login(service, "oidc", "reader")
    monkeypatch.setitem(demo_idp.SUBJECTS, "owner", existing)
    with pytest.raises(FederationError):
        await login(service, "profile", "owner")
    assert not await handler.list_records("federated_identity", {"connection_id": "profile"})
    assert (await handler.get("identity_user", {"user_id": existing})).display_name == "OIDC · 示例乙"


@pytest.mark.asyncio
async def test_old_binding_cannot_change_users(provider):
    service, handler = provider
    owner = await login(service, "profile", "owner")
    reader = await login(service, "profile", "reader")
    await handler.update("federated_identity", {"external_subject": owner}, {"user_id": reader})
    with pytest.raises(FederationError):
        await login(service, "profile", "owner")
    assert (await handler.get("identity_user", {"user_id": reader})).display_name == "OAuth · 示例乙"


@pytest.mark.parametrize("change", [
    {"logout_endpoint": "https://elsewhere.example.org/logout"},
    {"logout_endpoint": "http://127.0.0.1:49100/logout?redirect=unknown"},
    {"token_endpoint": "https://elsewhere.example.org/token"},
    {"userinfo_endpoint": "http://id.example.org/userinfo"},  # NOSONAR(S5332) Rejected URL, no HTTP request.
    {"tenant_field": None}, {"handoff_access_token": "true"}, {"surface": "manager"},
    {"organization_id": "invalid/org"}, {"organization_id": "__none__"},
    {"user_id_strategy": "display_name"},
    {"subject_prefix": ""}, {"subject_prefix": 123}, {"subject_prefix": " uuid~"},
    {"subject_prefix": "uuid~ "}, {"subject_prefix": "uuid ~"},
    {"redirect_uri": "https://app.example.org/v1/auth/federation/other/callback"},
    {"redirect_uri": "ftp://desk.example.org/idp/v1/auth/federation/profile/callback"},  # NOSONAR(S5332) Rejected URL.
    {"redirect_uri": HTTP_CALLBACK.replace(":9012", ":65536")},
    {"redirect_uri": f"{HTTP_CALLBACK}?extra=1"},
    {"redirect_uri": f"{HTTP_CALLBACK}#extra"},
])
def test_invalid_config_rejected(change):
    config = demo_idp.connections(49100, 49012)["connections"][0]
    with pytest.raises(ValueError) as error:
        UserInfoConfig.model_validate(dict(config, **change))
    assert config["client_secret"] not in str(error.value)
