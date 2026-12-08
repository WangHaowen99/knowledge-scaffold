"""Settings of the run orchestration. The integration fills them from onto-hub's ``config.py``.

Keys are values here (the config reads them from the env vars it names), never logged.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from onto_kit.caller import Access


@dataclass
class RunsSettings:
    # who is calling: the same ``Access`` the registry API uses (keys + trust mode + verifier)
    access: Access
    # where the run state lives (SQLite file ``runs.db``); ":memory:" for tests
    data_dir: str = "/data"
    # modeling-agent/v1 adapter
    modeling_url: str = ""
    modeling_key: str = ""
    # consumer-agent/v1 adapter
    consumer_url: str = ""
    consumer_key: str = ""
    # onto-data management API (ontology-data/v1 §3–§7), with onto-hub's ``hub`` key
    data_url: str = ""
    data_key: str = ""
    # onto-data's data gateway as the consumer engine reaches it (ontology-data/v1 §6)
    data_gateway_url: str = ""
    # the name of the env var (in the consumer engine) holding the gateway key, not a key
    data_gateway_token_env: str = "ONTODATA_GATEWAY_KEY"  # noqa: S105
    # kb-gateway (knowledge-provider/v1 paths), with onto-hub's key there
    kbgw_url: str = ""
    kbgw_key: str = ""
    # onto-hub as the adapters reach it, for ``base.zip_url`` and the consumer's ``zip_url``
    public_url: str = ""
    # Swarm's ``POST /trust/v1/token`` (swarm-trust/v1 §5): renew run tokens, get tokens for onto-data and kb-gateway
    swarm_token_url: str = ""
    # an OpenAI compatible chat endpoint for the two structured calls (objects a question needs, evidence linking);
    # empty means the rule-based fallbacks are used
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    llm_timeout_s: float = 30.0
    # the model name the shared settings show until an admin changes it
    model_name: str = ""
    # run event logs stay readable this long after a run ends (ontology-agent/v1 §5)
    event_retention_s: int = 24 * 3600
    # evidence and cards older than this are dropped (query logs in onto-data live 30 days)
    evidence_retention_days: int = 30
    # how many knowledge-base passages go to the consumer as context (consumer-agent/v1 §5: at most 6)
    search_top_k: int = 6
    # tests inject a transport routing all outgoing HTTP
    transport: httpx.AsyncBaseTransport | None = None
    # the web paths of the package page and the knowledge page, used in card links
    package_link: str = "/onto/packages/{package_id}/versions/{version}?tab={tab}"
    document_link: str = "/kb/{kb_id}/documents/{doc_id}"

    @property
    def trust_on(self) -> bool:
        return self.access.mode != "off"
