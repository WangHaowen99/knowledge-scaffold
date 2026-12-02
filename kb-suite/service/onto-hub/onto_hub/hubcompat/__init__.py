"""Hub-compatible read API (contract ontology-package/v1 §9.1).

The evaluation service fetches onto-hub's versions through it as if onto-hub were a knowledge-hub.

- ``api``: the routes under ``/hub-compat/api`` and ``install(app, *, registry, settings)``
- ``package``: release IDs, the zip served for a version, receipts
- ``auth``: auth-server access tokens (RS256, JWKS) and federated user names
"""
