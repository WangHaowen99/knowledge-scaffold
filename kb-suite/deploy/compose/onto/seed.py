"""Demo data for the ontology-package agents, through the services' public APIs only (`./kbsuite.sh seed-onto`).

- onto-hub: checks the demo package is registered. onto-hub registers it itself, from ``ONTOHUB_SEED_DIR``
  on an empty registry, because a release keeping its number (1.2.0, 1.3.0) and the provenance map of its
  materials are not part of the API.
- onto-data: creates the two demo connectors over the demo databases unless one with the same name exists
  (``POST /v1/connectors``), then tests each (``POST /v1/connectors/test``).

Runs on the deployment network with KBS_TRUST_MODE=off: the calls carry the plugin keys and act as the local
user. With the trust layer on, creating connectors needs a user's delegation token, so it only prints what to
enter on the connector page (no password).

Environment: ONTOHUB_URL, ONTOHUB_PLUGIN_KEY, ONTODATA_URL, ONTODATA_PLUGIN_KEY, ONTO_DEMO_PG_READER_PASSWORD,
ONTO_DEMO_NEO4J_PASSWORD, KBS_ONTO_TRUST_MODE (off). Nothing secret is printed.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any, Callable

import httpx

TIMEOUT_S = 30.0
OK, FAILED = 0, 1


@dataclass(frozen=True)
class DemoConnector:
    name: str
    type: str
    config: dict[str, Any]
    password_env: str


# the synthetic databases of compose.yaml (onto-demo-pg, onto-demo-neo4j) as the connector page would enter them
CONNECTORS = (
    DemoConnector("运行数据库", "postgresql",
                  {"host": "onto-demo-pg", "port": 5432, "database": "ops", "schema": "public", "user": "reader",
                   "readonly": True},
                  "ONTO_DEMO_PG_READER_PASSWORD"),
    DemoConnector("管网图谱", "neo4j",
                  {"uri": "bolt://onto-demo-neo4j:7687", "database": "neo4j", "user": "neo4j", "readonly": True},
                  "ONTO_DEMO_NEO4J_PASSWORD"),
)


class SeedError(RuntimeError):
    pass


def _items(payload: Any) -> list[dict]:
    """A list response, bare or as ``{"items": [...]}``."""
    raw = payload.get("items") if isinstance(payload, dict) else payload
    return [item for item in raw or [] if isinstance(item, dict)]


def _check(response: httpx.Response, what: str) -> Any:
    if response.status_code >= 400:
        raise SeedError(f"{what}: HTTP {response.status_code}")
    return response.json() if response.content else None


def check_packages(hub: httpx.Client, write: Callable[[str], Any]) -> int:
    packages = _items(_check(hub.get("v1/packages"), "onto-hub package list"))
    if not packages:
        write("onto-hub: no package registered (the demo package is only imported into an empty registry)\n")
        return FAILED
    for package in packages:
        write(f"onto-hub: {package.get('name')} current {package.get('current_version')}, "
              f"{package.get('versions_count')} version(s)\n")
    return OK


def ensure_connectors(data: httpx.Client, env: dict[str, str], write: Callable[[str], Any]) -> int:
    listed = _items(_check(data.get("v1/connectors"), "onto-data connector list"))
    existing = {item.get("name"): item for item in listed}
    outcome = OK
    for spec in CONNECTORS:
        item = existing.get(spec.name)
        if item is None:
            password = env.get(spec.password_env, "")
            if not password:
                write(f"onto-data: {spec.name} skipped, {spec.password_env} is empty\n")
                outcome = FAILED
                continue
            body = {"name": spec.name, "type": spec.type, "config": spec.config, "secrets": {"password": password}}
            item = _check(data.post("v1/connectors", json=body), f"creating {spec.name}") or {}
            write(f"onto-data: {spec.name} created\n")
        else:
            write(f"onto-data: {spec.name} exists\n")
        result = _check(data.post("v1/connectors/test", json={"connector_id": item.get("id"), "type": spec.type,
                                                               "config": spec.config}), f"testing {spec.name}") or {}
        state = "ok" if result.get("ok") else "failed"
        write(f"onto-data: {spec.name} test {state} {result.get('summary') or ''}".rstrip() + "\n")
        if not result.get("ok"):
            outcome = FAILED
    return outcome


def describe_connectors(write: Callable[[str], Any]) -> None:
    write("trust layer on: create the demo connectors on the connector page as an onto-admin user:\n")
    for spec in CONNECTORS:
        fields = ", ".join(f"{key}={value}" for key, value in spec.config.items())
        write(f"  {spec.name} ({spec.type}): {fields}; password: {spec.password_env} in onto.env\n")


def _client(base: str, key: str, transport: httpx.BaseTransport | None) -> httpx.Client:
    # trust_env=False: deployment-internal addresses never go through a proxy
    return httpx.Client(base_url=base.rstrip("/") + "/", headers={"Authorization": f"Bearer {key}"},
                        timeout=TIMEOUT_S, trust_env=False, transport=transport)


def main(env: dict[str, str] | None = None, write: Callable[[str], Any] = sys.stdout.write,
         transport: httpx.BaseTransport | None = None) -> int:
    env = dict(os.environ) if env is None else env
    if env.get("KBS_ONTO_TRUST_MODE", "off") != "off":
        write("trust layer on: both calls need a user; check the package on the package page\n")
        describe_connectors(write)
        return OK
    hub_url = env.get("ONTOHUB_URL", "http://onto-hub:8080")  # NOSONAR(S5332) deployment-internal address
    data_url = env.get("ONTODATA_URL", "http://onto-data:8080")  # NOSONAR(S5332) deployment-internal address
    try:
        with _client(hub_url, env.get("ONTOHUB_PLUGIN_KEY", ""), transport) as hub:
            packages = check_packages(hub, write)
        with _client(data_url, env.get("ONTODATA_PLUGIN_KEY", ""), transport) as data:
            connectors = ensure_connectors(data, env, write)
    except (SeedError, httpx.HTTPError, ValueError) as exc:
        write(f"seed failed: {exc}\n")
        return FAILED
    return packages or connectors


if __name__ == "__main__":
    sys.exit(main())
