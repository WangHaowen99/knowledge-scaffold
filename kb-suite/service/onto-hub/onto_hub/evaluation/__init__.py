"""Evaluation of package versions (contract ontology-package/v1 §9) on knowledge-scaffold's evaluation service.

The evaluation service only accepts auth-server tokens and keeps every record private to the user who started
it. onto-hub therefore starts each evaluation as that user (Swarm delegation → ``aud=ks-auth`` → RFC 8693
exchange at auth-server), keeps the token fresh while the run lasts, and stores a snapshot of the result that
every member of the package may read.

- ``api``: the §9 routes and ``install(app, *, registry, settings)``
- ``service``: ``Evaluations``, the orchestration (settings, start, monitor, snapshot, failures, optimization)
- ``client``: the evaluation service's HTTP API
- ``credentials``: delegation → auth-server token, renewal
- ``cases``, ``results``: question sets, per-case results, the attribution table of the suggestions
- ``store``: SQLite tables of this part (``<state_dir>/evaluation.sqlite3``)
- ``ports``: what this part needs from the registry and the consumer adapter
"""
