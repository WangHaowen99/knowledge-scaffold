"""onto-hub settings (environment variables with the ``ONTOHUB_`` prefix)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

TRUST_MODES = ("off", "optional", "required")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ONTOHUB_")

    # who may call: "name=ENV_VAR:cap,cap;..." with caps read, write, manage (key values come from the named env vars)
    keys: str = ""
    # the tenant packages belong to when calls carry no delegation token (trust off, or a bare service key)
    tenant: str = "default"
    # delegation tokens from Swarm (contract swarm-trust/v1): off | optional | required
    trust_mode: str = "off"
    trust_jwks_url: str = ""
    trust_issuer: str = "swarm"
    trust_audience: str = "onto-hub"
    # with trust_mode=required calls with these keys must carry a token (comma separated key names)
    trust_required_keys: str = "plugin,agent"
    # Swarm's token endpoint, to renew delegation tokens of long runs before they expire
    swarm_token_url: str = ""
    # SQLite database and the package files (``packages/<pid>/<ver>.zip``); compose mounts a volume here
    state_dir: str = "/data"
    # how the adapters reach onto-hub (zip_url of a version); empty = not reachable from outside
    public_url: str = ""
    # onto-data (contract ontology-data/v1): mapping counts and connectors of a version
    data_url: str = ""
    # outbound keys are named <callee>_<caller>_KEY: the key onto-hub presents to that service
    data_key: str = Field("", validation_alias=AliasChoices("ONTODATA_HUB_KEY"))
    # onto-data's data gateway as the consumer engine reaches it (ontology-data/v1 §6)
    data_gateway_url: str = ""
    # the env var (in the consumer adapter) holding the gateway key, not a key
    data_gateway_token_env: str = "ONTODATA_GATEWAY_KEY"
    # kb-gateway: titles, knowledge base names and existence of the documents provenance anchors point to
    kbgw_url: str = ""
    kbgw_key: str = Field("", validation_alias=AliasChoices("KBS_ONTOHUB_KEY"))
    # the agent adapters (contracts modeling-agent/v1, consumer-agent/v1); used by the runs part
    modeling_url: str = ""
    modeling_key: str = Field("", validation_alias=AliasChoices("MODELING_ADAPTER_HUB_KEY"))
    consumer_url: str = ""
    consumer_key: str = Field("", validation_alias=AliasChoices("CONSUMER_ADAPTER_HUB_KEY"))
    # an OpenAI compatible chat endpoint for the structured calls of the runs (objects a question needs,
    # evidence linking); empty = rule-based fallbacks
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    llm_timeout_s: float = 30.0
    # the model name the shared settings show until an admin changes it
    model_name: str = ""
    # web paths used in card links (the package page and the knowledge page inside Swarm)
    package_link: str = "/onto/packages/{package_id}/versions/{version}?tab={tab}"
    document_link: str = "/kb/{kb_id}/documents/{doc_id}"
    upstream_timeout_s: float = 10.0
    # largest package file accepted (contract: 64 MB)
    max_package_mb: int = 64
    # events of GET /v1/events stay replayable this long (contract: 30 minutes)
    event_buffer_s: int = 1800
    # demo deployments: register the packages found here when the registry is empty (see README)
    seed_dir: str = ""
    # Hub-compatible package API for the evaluation service (ontology-package/v1 §9.1): the service token it
    # sends (its EVAL_HUB_SERVICE_TOKEN) and how its users' auth-server tokens are checked
    hubcompat_service_token: str = ""
    ks_auth_jwks_url: str = ""
    ks_auth_issuer: str = ""
    ks_auth_audience: str = "knowledge-scaffold"
    # federated auth-server users are named <prefix><tenant>.<user>
    ks_auth_user_prefix: str = "kbs."

    def required_keys(self) -> frozenset[str]:
        return frozenset(k.strip() for k in self.trust_required_keys.split(",") if k.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
