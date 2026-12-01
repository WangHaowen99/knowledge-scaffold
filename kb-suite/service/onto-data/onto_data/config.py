"""Settings, all from ``ONTODATA_*`` environment variables (deployment notes in README)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ONTODATA_", populate_by_name=True)

    # "name=ENV_VAR:cap,cap;..." with capabilities read, manage, query (contract ontology-data/v1 §2)
    keys: str = ""
    tenant: str = "default"
    state_dir: str = "/data"
    # AES-256-GCM master key for connector passwords: 32 bytes, base64 or hex
    secret_key: str = ""

    # delegation tokens from Swarm (contract swarm-trust/v1): off | optional | required
    trust_mode: str = "off"
    trust_jwks_url: str = ""
    trust_issuer: str = "swarm"
    trust_audience: str = "onto-data"
    trust_required_keys: str = "plugin"
    # the key onto-hub calls with; onto-hub decides who may read query logs (contract §7)
    hub_key_name: str = "hub"

    # onto-hub, asked for package roles, object definitions and to register mapping revisions. Keys are
    # named <callee>_<caller>_KEY: the key onto-data shows onto-hub is ONTOHUB_DATA_KEY.
    hub_url: str = ""
    hub_key: str = Field("", validation_alias=AliasChoices("ONTOHUB_DATA_KEY"))
    hub_timeout_s: float = 15.0
    # Swarm's token endpoint (POST /trust/v1/token): turns the aud=onto-data delegation token into an
    # aud=onto-hub one before calling onto-hub for a user
    swarm_token_url: str = ""

    # an OpenAI compatible model for autofill and reranking; optional (rules are used without it)
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    llm_timeout_s: float = 60.0
    # what a model call may take inside a query: the consumer gives a gateway call about 30 s in all, and the rules
    # have answered already (a slower model means a ReadTimeout there, a 「连接错误」 to the consumer)
    llm_query_timeout_s: float = 12.0
    # what the optional review passes of 「AI 自动配置」 may take (they run side by side); the rule result stays
    llm_review_timeout_s: float = 40.0

    # egress: loopback and link-local are always refused; these CIDRs are refused too (the deployment
    # network). ``egress_allow`` lists hosts or CIDRs that are let through anyway (a demo database).
    egress_deny: str = ""
    egress_allow: str = ""

    # limits (contract §8)
    connect_timeout_s: int = 5
    statement_timeout_s: int = 15
    max_rows: int = 1000
    max_response_bytes: int = 4 * 1024 * 1024
    connector_concurrency: int = 4
    query_log_days: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()


def split_list(value: str) -> list[str]:
    return [part.strip() for part in (value or "").replace(";", ",").split(",") if part.strip()]
