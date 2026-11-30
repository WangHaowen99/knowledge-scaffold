"""Settings of the evaluation part (environment variables ``ONTOHUB_EVAL_*``).

Values the rest of onto-hub already has (state directory, Swarm token endpoint, data gateway, consumer
adapter) come from the onto-hub settings object. Secret values are read from the environment only and never
come from a configuration file.

Required for evaluations (without them starting one answers 503 and says which are missing):

- ``ONTOHUB_EVAL_URL``: the evaluation service's origin (it serves ``/evaluation/api``)
- the data gateway as the consumer engine reaches it (``ONTOHUB_EVAL_GATEWAY_URL``, default
  ``ONTOHUB_DATA_GATEWAY_URL``) and the gateway key itself in onto-hub's environment, in the variable named by
  ``ONTOHUB_EVAL_GATEWAY_TOKEN_ENV`` (default ``ONTOHUB_DATA_GATEWAY_TOKEN_ENV``, i.e. ``ONTODATA_GATEWAY_KEY``):
  the evaluation service hands it to the consumer engine with the data source
- ``ONTOHUB_EVAL_AUTH_TOKEN_URL``, ``ONTOHUB_EVAL_AUTH_CLIENT_SECRET``: auth-server's ``/token`` and the secret
  of client ``onto-hub`` (``ONTOHUB_EVAL_AUTH_CLIENT_ID``, ``ONTOHUB_EVAL_AUTH_AUDIENCE`` to change the defaults)
- ``ONTOHUB_SWARM_TOKEN_URL``, ``ONTOHUB_CONSUMER_URL`` and ``CONSUMER_ADAPTER_HUB_KEY`` (onto-hub settings)

Optional: ``ONTOHUB_EVAL_CONCURRENCY`` (4), ``ONTOHUB_EVAL_POLL_S`` (15), ``ONTOHUB_EVAL_TIMEOUT_S`` (30),
``ONTOHUB_EVAL_PREPARE_TIMEOUT_S`` (180), ``ONTOHUB_EVAL_RENEW_BELOW_S`` (600),
``ONTOHUB_EVAL_SUGGESTIONS_WAIT_S`` (2700), ``ONTOHUB_EVAL_SWARM_AUDIENCE`` (ks-auth),
``ONTOHUB_EVAL_SWARM_SCOPE`` (ks:act).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Mapping

# the environment variable holding the data gateway key (the same one onto-data checks)
DEFAULT_GATEWAY_KEY_VAR = "ONTODATA_GATEWAY_KEY"


def _text(env: Mapping[str, str], name: str, default: str = "") -> str:
    return (env.get(name) or "").strip() or default


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class EvalConfig:
    # the evaluation service, e.g. https://eval.example.com:5180 (its API lives under /evaluation/api)
    service_url: str = ""
    # onto-data's data gateway as the consumer engine reaches it, and the gateway key the engine sends
    gateway_url: str = ""
    gateway_token_env: str = DEFAULT_GATEWAY_KEY_VAR
    gateway_token: str = field(default="", repr=False)
    # RFC 8693 exchange at auth-server, client onto-hub (client_secret_basic)
    auth_token_url: str = ""
    auth_client_id: str = "onto-hub"
    auth_client_secret: str = field(default="", repr=False)
    auth_audience: str = "knowledge-scaffold"
    # the delegation (aud=onto-hub) is narrowed at Swarm to this audience and scope before the exchange
    swarm_token_url: str = ""
    swarm_audience: str = "ks-auth"
    swarm_scope: str = "ks:act"
    # the consumer adapter (contract consumer-agent/v1) names each user's evaluation workspace
    consumer_url: str = ""
    consumer_key: str = field(default="", repr=False)
    state_dir: str = "/data"
    # questions asked at the same time in one run (evaluation service: 1–16)
    concurrency: int = 4
    poll_s: float = 15.0
    timeout_s: float = 30.0
    # preparing downloads and checks the package at the Hub
    prepare_timeout_s: float = 180.0
    # an auth-server token with less than this left is exchanged again and handed to the running evaluation
    renew_below_s: float = 600.0
    # how long after a run stops the attribution (suggestions) is waited for
    suggestions_wait_s: float = 2700.0

    def missing(self) -> list[str]:
        """Names of the settings an evaluation cannot start without."""
        required = (("ONTOHUB_EVAL_URL", self.service_url), ("ONTOHUB_EVAL_GATEWAY_URL", self.gateway_url),
                    (self.gateway_token_env, self.gateway_token),
                    ("ONTOHUB_EVAL_AUTH_TOKEN_URL", self.auth_token_url),
                    ("ONTOHUB_EVAL_AUTH_CLIENT_SECRET", self.auth_client_secret),
                    ("ONTOHUB_SWARM_TOKEN_URL", self.swarm_token_url), ("ONTOHUB_CONSUMER_URL", self.consumer_url))
        return [name for name, value in required if not value]

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, settings: Any = None) -> "EvalConfig":
        env = os.environ if env is None else env

        def shared(attribute: str, default: str = "") -> str:
            return str(getattr(settings, attribute, "") or default)

        token_env = _text(env, "ONTOHUB_EVAL_GATEWAY_TOKEN_ENV",
                          shared("data_gateway_token_env", DEFAULT_GATEWAY_KEY_VAR))
        concurrency = int(_number(env, "ONTOHUB_EVAL_CONCURRENCY", 4))
        if concurrency > 16:
            raise ValueError("ONTOHUB_EVAL_CONCURRENCY must be at most 16")
        return cls(
            service_url=_text(env, "ONTOHUB_EVAL_URL"),
            gateway_url=_text(env, "ONTOHUB_EVAL_GATEWAY_URL") or shared("data_gateway_url"),
            gateway_token_env=token_env,
            gateway_token=_text(env, token_env),
            auth_token_url=_text(env, "ONTOHUB_EVAL_AUTH_TOKEN_URL"),
            auth_client_id=_text(env, "ONTOHUB_EVAL_AUTH_CLIENT_ID", "onto-hub"),
            auth_client_secret=_text(env, "ONTOHUB_EVAL_AUTH_CLIENT_SECRET"),
            auth_audience=_text(env, "ONTOHUB_EVAL_AUTH_AUDIENCE", "knowledge-scaffold"),
            swarm_token_url=shared("swarm_token_url"),
            swarm_audience=_text(env, "ONTOHUB_EVAL_SWARM_AUDIENCE", "ks-auth"),
            swarm_scope=_text(env, "ONTOHUB_EVAL_SWARM_SCOPE", "ks:act"),
            consumer_url=shared("consumer_url"),
            consumer_key=shared("consumer_key"),
            state_dir=shared("state_dir", "/data"),
            concurrency=concurrency,
            poll_s=_number(env, "ONTOHUB_EVAL_POLL_S", 15.0),
            timeout_s=_number(env, "ONTOHUB_EVAL_TIMEOUT_S", 30.0),
            prepare_timeout_s=_number(env, "ONTOHUB_EVAL_PREPARE_TIMEOUT_S", 180.0),
            renew_below_s=_number(env, "ONTOHUB_EVAL_RENEW_BELOW_S", 600.0),
            suggestions_wait_s=_number(env, "ONTOHUB_EVAL_SUGGESTIONS_WAIT_S", 2700.0),
        )
