"""Exercise the Web route and local publish API together with a synthetic Skill."""

import pytest
from starlette.requests import Request

from agent_gateway.channel_manager.web.asset_publish_auth import authorize_publish
from agent_gateway.channel_manager.web.http_routes.mapped import MAPPED_ROUTES
from agent_gateway.channel_manager.web.web_http_routes import _envelope_from_res, _params_from_mapped_route
from jiuwenswarm.server.runtime.marketplace.asset_publish_api import AssetPublishAPI, PublishAPIError


@pytest.fixture
def request_with_identity():
    return Request({
        "type": "http",
        "method": "POST",
        "headers": [(b"x-user-id", b"operator_a"), (b"x-group-id", b"group_demo"), (b"x-bot-id", b"bot_demo")],
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["describe", "prepare", "commit", "records", "status", "local_status"])
async def test_publish_keeps_user_identity_out_of_business_fields(request_with_identity, operation):
    route = next(item for item in MAPPED_ROUTES if item.rpc_method == f"assets.publish.{operation}")
    params = await _params_from_mapped_route(request_with_identity, route, {})
    assert "user_id" not in params
    assert request_with_identity.headers["x-user-id"] == "operator_a"
    assert params["group_id"] == "group_demo"
    assert params["bot_id"] == "bot_demo"


@pytest.mark.asyncio
async def test_skill_defaults_before_hub_login_and_rejected_body_identity(request_with_identity, tmp_path):
    route = next(item for item in MAPPED_ROUTES if item.rpc_method == "assets.publish.describe")
    source = tmp_path / "example-skill"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: example-skill\ndescription: Synthetic test\n---\n", encoding="utf-8")
    api = AssetPublishAPI(tmp_path / "state", resolver=lambda kind, local_id: source, auth_mode="gitcode")

    async def describe(body):
        params = await _params_from_mapped_route(request_with_identity, route, body)
        params = await authorize_publish(
            method=route.rpc_method, params=params, routed_username="operator_a", iam_user_id=None,
            iam_username=None, authorization=None, mode="gitcode",
        )
        return await api.call("describe", params, gateway_user="operator_a")

    try:
        reference = {"kind": "skill", "local_id": source.name}
        result = await describe(reference)
        assert result["defaults"]["asset_name"] == source.name
        assert result["defaults"]["display_name"] == source.name
        assert result["defaults"]["description"] == "Synthetic test"
        assert result["records"] == []
        with pytest.raises(PublishAPIError, match="INVALID_PARAMETERS") as rejected:
            await describe({**reference, "user_id": "operator_b"})
        _, status = _envelope_from_res({"ok": False, "code": str(rejected.value)}, "example", rpc_method=route.rpc_method)
        assert status == 400
    finally:
        await api.close()


@pytest.mark.asyncio
async def test_other_routes_still_receive_user_id(request_with_identity):
    route = next(item for item in MAPPED_ROUTES if item.rpc_method == "marketplace.auth_mode")
    params = await _params_from_mapped_route(request_with_identity, route, {})
    assert params["user_id"] == "operator_a"
