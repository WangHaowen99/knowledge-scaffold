"""Process-wide gateway state and FastAPI dependencies."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field, replace
from time import monotonic
from typing import Mapping

from fastapi import Request

from .auth import KeyRing, Principal, extract_token
from .authz import Authorization
from .config import get_settings
from .mineru import Checks, Store
from .registry import Registry


class UploadScopes:
    def __init__(self) -> None:
        self._uploads: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def remember(self, upload_id: str, kb_id: str) -> None:
        self._uploads[upload_id] = (kb_id, monotonic() + 86400)
        self._uploads.move_to_end(upload_id)
        if len(self._uploads) > 10000:
            self._uploads.popitem(last=False)

    def lookup(self, upload_id: str) -> str | None:
        entry = self._uploads.get(upload_id)
        return entry[0] if entry and entry[1] > monotonic() else None

    def forget(self, upload_id: str) -> None:
        self._uploads.pop(upload_id, None)


@dataclass
class State:
    registry: Registry
    keys: KeyRing
    mineru: Store = field(default_factory=lambda: Store(get_settings().state_dir))
    mineru_checks: Checks = field(default_factory=lambda: Checks(get_settings().state_dir))
    authz: Authorization = field(default_factory=lambda: Authorization(get_settings()))
    upload_scopes: UploadScopes = field(default_factory=UploadScopes)


_state: State | None = None


def set_state(new_state: State | None) -> None:
    global _state
    _state = new_state


def state() -> State:
    if _state is None:
        raise RuntimeError("kb-gateway is not started")
    return _state


def registry() -> Registry:
    return state().registry


async def authenticate(headers: Mapping[str, str], capability: str) -> Principal:
    gateway = state()
    principal = gateway.keys.authenticate(extract_token(headers))
    if gateway.authz.settings.authz_mode != "off":
        user_header = headers.get(gateway.authz.settings.user_token_header.lower())
        if user_header is not None:
            principal = replace(principal, end_user=await gateway.authz.user(user_header))
    principal.require(capability)
    return principal


async def caller(request: Request, capability: str) -> Principal:
    return await authenticate(request.headers, capability)


def need(capability: str):
    async def dependency(request: Request) -> Principal:
        return await caller(request, capability)

    return dependency
