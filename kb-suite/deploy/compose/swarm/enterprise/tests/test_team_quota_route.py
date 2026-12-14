# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from jiuwenswarm.common.request_identity import apply_routing_metadata
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests
from jiuwenswarm.server.context import RequestContext


class TeamQuotaRouting(unittest.IsolatedAsyncioTestCase):
    async def test_quota_uses_registered_handler_with_request_identity(self):
        host = ExecutionRequests()
        host.services = SimpleNamespace(send=AsyncMock(), encode_response=Mock())
        routing = {
            "group_id": "demo-group",
            "bot_id": "demo-bot",
            "user_id": "demo-user",
        }
        request = AgentRequest(
            request_id="synthetic-request",
            channel_id="web",
            session_id="shared_user_demo-user",
            req_method=ReqMethod.TEAM_QUOTA_GET,
            metadata=apply_routing_metadata({}, routing),
        )
        sink = SimpleNamespace(send_response=AsyncMock())
        services = Mock()
        services.execution_runtime.return_value = SimpleNamespace()
        ctx = RequestContext(
            request=request,
            sink=sink,
            services=services,
            connection_id="synthetic-connection",
        )
        quota = Mock()
        quota.snapshot_user.return_value = {"active_leases": 2}

        async def run_sync(function, *args):
            return function(*args)

        with (
            patch(
                "jiuwenswarm.server.runtime.session.lifecycle.state",
                return_value={
                    "blocked": True, "deleted": True,
                    "operation": {"kind": "delete", "status": "completed"},
                },
            ),
            patch(
                "jiuwenswarm.infrastructure.db.team_store_actor.run_team_store",
                run_sync,
            ),
            patch(
                "jiuwenswarm.server.context.build_ws_request_context", return_value=ctx
            ),
            patch(
                "jiuwenswarm.enterprise.team.quota.get_team_quota_service",
                return_value=quota,
            ),
        ):
            await host.dispatch_parsed_request(None, request, asyncio.Lock())
        sink.send_response.assert_awaited_once()
        result = sink.send_response.await_args.args[0]
        self.assertTrue(result.ok, result.payload)
        self.assertEqual(result.payload, {"active_leases": 2})
        owner = quota.snapshot_user.call_args.args[0]
        self.assertEqual(
            (owner.group_id, owner.bot_id, owner.user_id),
            ("demo-group", "demo-bot", "demo-user"),
        )


if __name__ == "__main__":
    unittest.main()
