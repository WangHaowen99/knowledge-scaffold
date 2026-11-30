"""Process-wide gateway state and FastAPI dependencies."""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import Request

from .auth import KeyRing, Principal, extract_token
from .config import get_settings
from .mineru import Checks, Store
from .registry import Registry


@dataclass
class State:
    registry: Registry
    keys: KeyRing
    mineru: Store = field(default_factory=lambda: Store(get_settings().state_dir))
    mineru_checks: Checks = field(default_factory=lambda: Checks(get_settings().state_dir))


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


def caller(request: Request, capability: str) -> Principal:
    principal = state().keys.authenticate(extract_token(request.headers))
    principal.require(capability)
    return principal


def need(capability: str):
    def dependency(request: Request) -> Principal:
        return caller(request, capability)

    return dependency
