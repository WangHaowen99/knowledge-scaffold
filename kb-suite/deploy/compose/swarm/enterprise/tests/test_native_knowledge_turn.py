# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from jiuwenswarm.trust.knowledge import prepare_knowledge_turn
from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn
from jiuwenswarm.channels.web import enterprise_kb_suite as suite


class NativeKnowledge(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_user_text_and_carries_selected_scope(self):
        turn = UserTurn(
            text="synthetic question", channel="web", language="en", files={}
        )
        req = SimpleNamespace(session_id="example-session")
        refs = [{"kb_id": "example-first", "name": "Synthetic base"}]
        applicable = "jiuwenswarm.server.runtime.agent_adapter.prompt_context.is_prompt_context_applicable"
        with (
            patch("jiuwenswarm.trust.knowledge.is_enterprise", return_value=True),
            patch(applicable, return_value=True),
            patch(
                "jiuwenswarm.trust.knowledge.TenantContext.current_triple",
                return_value=("example-group", "example-bot", "example-user"),
            ),
            patch.object(
                suite,
                "knowledge",
                AsyncMock(
                    side_effect=[
                        {"status": 200, "body": {"kbs": refs}},
                        {"status": 200, "body": {"items": []}},
                    ]
                ),
            ) as call,
        ):
            result = await prepare_knowledge_turn(turn, req)
            self.assertEqual(result.text, turn.text)
            self.assertIn("example-first", result.render())
            self.assertIn("selectedKnowledgeBases", result.render())
            routing = {
                "group_id": "example-group",
                "bot_id": "example-bot",
                "user_id": "example-user",
            }
            self.assertEqual(
                call.await_args.kwargs["session"],
                suite.session_key(routing, req.session_id),
            )

    async def test_personal_edition_unchanged(self):
        turn = object()
        with patch("jiuwenswarm.trust.knowledge.is_enterprise", return_value=False):
            self.assertIs(await prepare_knowledge_turn(turn, None), turn)


if __name__ == "__main__":
    unittest.main()
