"""Harness providers for kb-suite's ontology agents (``kb-modeling``, ``kb-consumer``).

Both translate the openJiuwen HarnessProtocol into onto-hub runs (contract
``ontology-agent/v1``); which agent runs is the only difference.
"""

from .config import OntoHarnessConfig
from .harness import ConsumerHarness, ModelingHarness, OntoHubHarness
from .provider import ConsumerHarnessProvider, ModelingHarnessProvider

__all__ = [
    "ConsumerHarness",
    "ConsumerHarnessProvider",
    "ModelingHarness",
    "ModelingHarnessProvider",
    "OntoHarnessConfig",
    "OntoHubHarness",
]
