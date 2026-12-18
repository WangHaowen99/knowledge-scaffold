# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit
from types import SimpleNamespace
from jiuwenswarm.trust.knowledge import prepare_knowledge_turn
from jiuwenswarm.trust.selected_documents import sync_document_tool
from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn
from jiuwenswarm.channels.web import enterprise_kb_suite as suite


class NativeKnowledge(unittest.IsolatedAsyncioTestCase):
    async def prepare(self, refs, page, *, hits=8, query="看下知识库有多少文件"):
        """Synthetic document inventory and search hits, with no external services."""
        async def respond(routing, method, path, *, session, body=None):
            if path.endswith("/knowledge-context"):
                return {"status": 200, "body": {"kbs": refs}}
            if path == "/v1/search":
                return {"status": 200, "body": {"items": [
                    {"kb_id": "demo", "doc_id": str(i // 2), "content": "synthetic excerpt"}
                    for i in range(hits)
                ]}}
            return page

        req = SimpleNamespace(session_id="example-session", metadata={})
        turn = UserTurn(text=query, channel="web", language="zh", files={})
        with (
            patch("jiuwenswarm.trust.knowledge.is_enterprise", return_value=True),
            patch("jiuwenswarm.server.runtime.agent_adapter.prompt_context.is_prompt_context_applicable",
                  return_value=True),
            patch("jiuwenswarm.trust.knowledge.TenantContext.current_triple",
                  return_value=("example-group", "example-bot", "operator_a")),
            patch.object(suite, "knowledge", side_effect=respond) as call,
        ):
            result = await prepare_knowledge_turn(turn, req)
        self.assertEqual(result.text, query)
        block = next(b for b in result.prepared_contexts if b.name == "selectedKnowledgeBases")
        return json.loads(block.text.splitlines()[-1]), call

    async def test_file_count_is_independent_of_chunks_and_parse_progress(self):
        data, _ = await self.prepare([{"kb_id": "demo"}], {
            "status": 200, "body": {"stats": {"documents": 16, "completed": 8}},
        })
        self.assertEqual(data["document_counts"]["total"], 16)
        self.assertEqual(data["document_counts"]["scopes"][0]["completed"], 8)
        self.assertEqual(len(data["evidence"]["items"]), 8)

    async def test_empty_and_unknown_counts_are_distinct(self):
        for reply, expected in [
            ({"status": 200, "body": {"stats": {"documents": 0}}}, 0),
            ({"status": 200, "body": {"stats": {"completed": 8}}}, None),
            ({"status": 503}, None),
        ]:
            data, _ = await self.prepare([{"kb_id": "demo"}], reply)
            self.assertEqual(data["document_counts"]["total"], expected)

    async def test_folder_count_ignores_stale_picker_and_overlapping_children(self):
        refs = [{"kb_id": "demo", "folder": {"path": path, "documents": 99}}
                for path in ("guide/start", "guide")]
        data, call = await self.prepare(refs, {"status": 200, "body": {"items": [
            {"path": "guide", "documents": 5}, {"path": "guide/start", "documents": 2},
            {"path": "guide-old", "documents": 11},
        ]}})
        self.assertEqual(data["document_counts"]["total"], 5)
        self.assertNotIn("99", json.dumps(data))
        self.assertIn("/v1/kbs/demo/folders", [args.args[2] for args in call.await_args_list])

    async def test_listing_rechecks_current_selection_and_paginates_within_folder(self):
        cards = []
        manager = SimpleNamespace(add=cards.append, list=lambda: cards)
        adapter = SimpleNamespace(_instance=SimpleNamespace(ability_manager=manager),
                                  _tool_owner_id=lambda: "synthetic", _register_agent_owned_tool=Mock(),
                                  _remove_registered_tools=Mock())
        refs = [{"kb_id": "demo", "folder": {"path": "guide/示例"}}]
        page = {"total": 16, "items": [{"kb_id": "demo", "folder_path": "guide/示例/start",
                                        "file_name": "synthetic.md", "parse_status": "completed"}]}
        with (
            patch("jiuwenswarm.trust.knowledge.TenantContext.current_triple",
                  return_value=("example-group", "example-bot", "operator_a")),
            patch.object(suite, "knowledge", side_effect=[
                {"status": 200, "body": {"kbs": refs}}, {"status": 200, "body": page},
                {"status": 200, "body": {"kbs": []}},
            ]) as call,
        ):
            sync_document_tool(adapter, "example-session", {"_selected_knowledge": True})
            tool = adapter._register_agent_owned_tool.call_args.args[0]
            result = await tool.invoke({"kb_id": "demo", "offset": 10, "limit": 1})
            self.assertEqual(result["total"], 16)
            self.assertEqual(result["items"][0]["name"], "synthetic.md")
            query = parse_qs(urlsplit(call.await_args.args[2]).query)
            self.assertEqual(query["folder"], ["guide/示例"])
            self.assertEqual(query["offset"], ["10"])
            self.assertEqual(query["limit"], ["1"])
            self.assertIn("error", await tool.invoke({"kb_id": "demo"}))
            self.assertEqual(call.await_count, 3)
            sync_document_tool(adapter, "example-session", {})
            adapter._remove_registered_tools.assert_called_once_with([tool])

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
                        {"status": 200, "body": {"stats": {"documents": 16}}},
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
