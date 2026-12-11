# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""Verified enterprise tenants never fall back to deployment-wide defaults."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from openjiuwen.harness_providers.base import ProviderStartupError

from deepanalyze_harness import DeepAnalyzeConfig
from test_harness import FakeDA, context, make


async def test_enterprise_uses_context_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = make(FakeDA(), monkeypatch, tenant_id="legacy-default", context_tenant_required=True)
    monkeypatch.setenv("DA_ENGINE_SECRET", "synthetic-engine-secret")
    await harness.start(context(metadata={"tenant_id": "tenant-a"}))
    try:
        assert harness._tenant_id == "tenant-a"
        assert harness._session_id.startswith("tenant-a:")
    finally:
        await harness.stop()


async def test_enterprise_rejects_missing_context_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = make(FakeDA(), monkeypatch, tenant_id="legacy-default", context_tenant_required=True)
    monkeypatch.setenv("DA_ENGINE_SECRET", "synthetic-engine-secret")
    with pytest.raises(ProviderStartupError):
        await harness.start(context())


async def test_standalone_retains_explicit_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = make(FakeDA(), monkeypatch, tenant_id="standalone")
    monkeypatch.setenv("DA_ENGINE_SECRET", "synthetic-engine-secret")
    await harness.start(context(metadata={"tenant_id": "context-tenant"}))
    try:
        assert harness._tenant_id == "standalone"
    finally:
        await harness.stop()


def test_both_providers_accept_enterprise_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    for prefix in ("DA_", "LF_"):
        monkeypatch.setenv(prefix + "CONTEXT_TENANT_REQUIRED", "true")
        config = DeepAnalyzeConfig.from_mapping({"base_url": "https://engine.example.org"}, env_prefix=prefix)
        assert config.context_tenant_required is True


async def test_enterprise_selection_uses_tenant_qualified_host_session(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.knowledge_context = {"kbs": [{"kb_id": "example-first"}, {"kb_id": "example-second"}]}
    harness = make(fake, monkeypatch, context_tenant_required=True,
                   kb_gateway_url="https://knowledge.example.org")
    harness._host_session_id = "example-session"
    harness._tenant_id = "example-tenant"
    harness._identity.token = AsyncMock(return_value="")
    assert await harness._picked_kbs() == ["example-first", "example-second"]
    assert fake.calls[-1][1] == "/v1/sessions/example-tenant:example-session/knowledge-context"
    harness._identity.token.assert_awaited_once_with(
        "example-tenant:example-session", audience="kb-gateway", scope="kb:read")
