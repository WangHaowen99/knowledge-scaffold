"""Provider factories (entry points ``openjiuwen.harness_providers``: ``kb-modeling``, ``kb-consumer``).

One code base, two wheels: each wheel declares exactly one entry point (a Swarm
custom agent has one), see ``packaging/``.
"""

from __future__ import annotations

from typing import Any

from openjiuwen.harness_protocol import HarnessCard, JsonObject

from .config import OntoHarnessConfig
from .harness import ConsumerHarness, ModelingHarness, OntoHubHarness


class _OntoHubProvider:
    harness_class: type[OntoHubHarness] = OntoHubHarness

    @property
    def card(self) -> HarnessCard:
        return self.harness_class.card

    def create(self, config: JsonObject) -> OntoHubHarness:
        """An unstarted harness; no network until the host starts it."""
        return self.harness_class(OntoHarnessConfig.from_mapping(config))

    @staticmethod
    def model_config(choice: Any, *, fallback: Any = None) -> JsonObject:
        """``ModelConfigProvider`` hook: the agents behind onto-hub use the model set there (shared settings)."""
        del choice, fallback
        return {}


class ModelingHarnessProvider(_OntoHubProvider):
    harness_class = ModelingHarness


class ConsumerHarnessProvider(_OntoHubProvider):
    harness_class = ConsumerHarness


__all__ = ["ConsumerHarnessProvider", "ModelingHarnessProvider"]
