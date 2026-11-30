"""System plugin ``kb-onto-settings``: the two settings sections and the session context for Jiuwen.

Handlers (registered at USER level):

* ``ui.ready`` / ``ui.change`` on this package's ``application.settings`` items: draw the
  third-party agents (with on/off switches) or the shared settings, read from onto-hub;
* ``prompt.context``: add the knowledge bases and package picked for the session as one
  named block. A failure leaves the message as it was.

Other packages' UI events pass through untouched.
"""

from __future__ import annotations

import logging
from typing import Any

from jiuwenswarm.extensions_v2.event_types.prompt_context import PromptContextBlock, PromptContextResult
from jiuwenswarm.extensions_v2.webui.call_context import current_connection
from jiuwenswarm.extensions_v2.webui.models import UiRenderInput

from .hub import HubError, OntoHub
from .views import CONTEXT_BLOCK, KNOWN_AVATARS, TOGGLE_ACTION, agents_view, context_text, message, shared_view

logger = logging.getLogger(__name__)

PACKAGE_ID = "kb-onto-settings"
SETTINGS_SLOT = "application.settings"
AGENTS_ITEM = "agents"
SHARED_ITEM = "shared"


def _connection_user() -> str:
    connection = current_connection()
    user = str(getattr(connection, "user_id", "") or "") if connection is not None else ""
    return "" if user == "default" else user


def _request_user() -> str:
    try:
        from jiuwenswarm.trust.runtime import current_user
    except ImportError:
        return ""
    return current_user()


class KbOntoSettings:
    def __init__(self, hub: OntoHub | None = None) -> None:
        self._hub = hub

    def hub(self) -> OntoHub:
        return self._hub or OntoHub()

    def register(self, registrar: Any) -> None:
        registrar.register_event_handler("ui.ready", self.on_ui, {}, "user")
        registrar.register_event_handler("ui.change", self.on_ui, {}, "user")
        registrar.register_event_handler("prompt.context", self.on_prompt_context, {}, "user")

    # -- settings ------------------------------------------------------------

    @staticmethod
    def _ours(request: Any) -> bool:
        target = getattr(request, "target", None)
        if target is None or target.package_id != PACKAGE_ID:
            return False
        return target.slot_id == SETTINGS_SLOT and target.instance_key in (AGENTS_ITEM, SHARED_ITEM)

    async def on_ui(self, event: Any, ops: Any, next_handler: Any) -> Any:
        request = event.event_input
        if not self._ours(request):
            return await next_handler(event)
        user = _connection_user()
        note = ""
        if request.event_type == "ui.change":
            note = await self._toggle(user, request.payload)
        if request.target.instance_key == AGENTS_ITEM:
            root = await self._agents(ops, user, note)
        else:
            root = await self._shared(user)
        await ops.ui.render(UiRenderInput(request.target, root))
        return await next_handler(event)

    async def _toggle(self, user: str, payload: Any) -> str:
        action = payload.get("action_id") if isinstance(payload, dict) else None
        args = payload.get("args") if isinstance(payload, dict) else None
        data = payload.get("data") if isinstance(payload, dict) else None
        if action != TOGGLE_ACTION or not isinstance(args, dict) or not isinstance(data, dict):
            return ""
        try:
            await self.hub().set_agent_enabled(user, str(args.get("id") or ""), data.get("checked") is True)
        except HubError as exc:
            return f"没有改成：{exc}"
        return ""

    async def _agents(self, ops: Any, user: str, note: str) -> Any:
        try:
            agents = await self.hub().agents(user)
        except HubError as exc:
            return message(str(exc), danger=True)
        avatars: dict[str, str] = {}
        for agent_id in KNOWN_AVATARS:
            try:
                avatars[agent_id] = await ops.ui.asset_url(f"{agent_id}.png")
            except (ValueError, OSError) as exc:
                logger.info("[kb-onto-settings] no avatar for %s: %s", agent_id, type(exc).__name__)
        return agents_view(agents, avatars, note=note)

    async def _shared(self, user: str) -> Any:
        try:
            return shared_view(await self.hub().shared_settings(user))
        except HubError as exc:
            return message(str(exc), danger=True)

    # -- prompt context ------------------------------------------------------

    async def on_prompt_context(self, event: Any, ops: Any, next_handler: Any) -> Any:
        result = await next_handler(event)
        session = getattr(ops, "session_context", None)
        session_id = str(getattr(session, "session_id", "") or "")
        hub = self.hub()
        if not session_id or not hub.configured:
            return result
        try:
            context = await hub.session_context(_request_user(), session_id)
        except HubError as exc:
            logger.info("[kb-onto-settings] no session context for the message: %s", exc)
            return result
        text = context_text(context or {})
        if not text:
            return result
        blocks = [block for block in result.blocks if block.name != CONTEXT_BLOCK]
        blocks.append(PromptContextBlock(name=CONTEXT_BLOCK, text=text))
        return PromptContextResult(blocks=blocks, instructionFiles=result.instructionFiles)


def create_extension() -> KbOntoSettings:
    return KbOntoSettings()
