"""modeling-adapter: the modeling-agent/v1 contract on top of onto-modeling's ``/api/v1`` (PR 555).

- ``config``: settings from ``MODELING_ADAPTER_*`` environment variables
- ``identity``: which engine token a call uses (Swarm delegation -> auth-server exchange, or a static account)
- ``engine``: the onto-modeling HTTP + SSE client
- ``store``: SQLite (workspaces, material sources, runs, run events, questions, releases, idempotency)
- ``translate``: engine data -> contract shapes (steps, questions, check, materials, changes, sentences)
- ``runs``: one driver per build run, turning the engine's streams into contract events
- ``api``: the HTTP routes
"""

__version__ = "0.1.0"
CONTRACT = "modeling-agent/v1"
