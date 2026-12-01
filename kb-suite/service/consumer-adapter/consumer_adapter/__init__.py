"""consumer-adapter: contract consumer-agent/v1 over the agent-solution consumer's ``/agentic/*`` API.

- ``engine``: HTTP client of the consumer backend (errors, SSE with resume)
- ``identity``: the consumer token for a caller (delegation → Swarm → auth-server, or a static account)
- ``packages``: package cache, per-user engine workspaces, import and data-source setup
- ``relay``: the data gateway relay that records the request ids the consumer sends to onto-data
- ``normalize``: engine tool calls → contract ``kind`` / target / output (pure functions)
- ``runs``: run state, event pump, follow-up questions, cancel
"""

__version__ = "0.1.0"
