"""Shared pieces of the ontology services (onto-hub, onto-data, modeling-adapter, consumer-adapter).

- ``keys``: service keys configured as ``name=ENV_VAR:cap,cap;...`` (no key value in config)
- ``delegation``: Swarm delegation tokens (contract ``swarm-trust/v1``): verify, renew
- ``caller``: who is calling (key) and for whom (token), with the off/optional/required modes
- ``errors``: the ``{"error": {"code", "message"}}`` shape
- ``sse``: an append-only event log per stream with sequence numbers and replay
"""

__version__ = "0.1.0"
