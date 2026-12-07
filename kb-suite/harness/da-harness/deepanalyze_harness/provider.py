"""Provider factory (entry point ``openjiuwen.harness_providers: deepanalyze``)."""

from __future__ import annotations

from typing import Any

from openjiuwen.harness_protocol import HarnessCard, JsonObject

from .config import DeepAnalyzeConfig
from .harness import DeepAnalyzeHarness


class DeepAnalyzeHarnessProvider:
    """Validate configuration and create an unstarted DeepAnalyze harness."""

    @property
    def card(self) -> HarnessCard:
        return DeepAnalyzeHarness.card

    @staticmethod
    def create(config: JsonObject) -> DeepAnalyzeHarness:
        return DeepAnalyzeHarness(DeepAnalyzeConfig.from_mapping(config))

    @staticmethod
    def model_config(choice: Any, *, fallback: Any = None) -> JsonObject:
        """``ModelConfigProvider`` hook mapping Swarm's ``ModelChoice`` to ``model_config``.

        Built-in choices without an endpoint keep DA's own deployment model;
        host-supplied endpoint choices forward the proxy/endpoint config via
        ``runtimeConfig.modelConfig``.
        """
        del fallback
        if choice is None:
            return {}
        endpoint = getattr(choice, "endpoint", None)
        model = str(getattr(choice, "model", None) or "").strip()
        if endpoint is None or not model:
            return {}
        api_base = str(getattr(endpoint, "api_base", None) or "").strip().rstrip("/")
        api_key = str(getattr(endpoint, "api_key", None) or "").strip()
        provider = str(getattr(endpoint, "provider", None) or "openai").strip() or "openai"
        if not api_base or not api_key:
            return {}
        return {
            "model_config": {
                "provider": provider,
                "baseUrl": api_base,
                "apiKey": api_key,
                "model": model,
            }
        }


__all__ = ["DeepAnalyzeHarnessProvider"]
