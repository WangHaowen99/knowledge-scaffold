"""Neo4j 5 (community) in Docker with the demo graph (``deploy/compose/onto/demo/db/neo4j.cypher``).

Run with ``python -m pytest -m neo4j``; the container is removed afterwards.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from onto_data.connectors.base import ConnectorFailure, Limits, Source
from onto_data.connectors.graph import GraphConnector
from onto_data.egress import EgressPolicy
from onto_data.mapping.engine import map_graph
from onto_data.query.build import Args, build_cypher

pytestmark = pytest.mark.neo4j
SEED = Path(__file__).resolve().parents[3] / "deploy" / "compose" / "onto" / "demo" / "db" / "neo4j.cypher"
IMAGE = "neo4j:5-community"


DOCKER = shutil.which("docker") or "docker"


def _docker(*args: str) -> str:
    return subprocess.run(  # NOSONAR(S4721) test-only docker CLI, argv list without a shell
        [DOCKER, *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def graph():
    if shutil.which("docker") is None:
        pytest.skip("docker is not available")
    password = secrets.token_urlsafe(16)
    name = "onto-data-neo4j-" + secrets.token_hex(4)
    _docker("run", "--rm", "-d", "--name", name, "-e", f"NEO4J_AUTH=neo4j/{password}",
            "-v", f"{SEED}:/seed/neo4j.cypher:ro", "-p", "127.0.0.1::7687", IMAGE)
    try:
        port = int(_docker("port", name, "7687/tcp").splitlines()[0].rsplit(":", 1)[1])
        deadline = time.time() + 120
        while time.time() < deadline:
            done = subprocess.run(  # NOSONAR(S4721) test-only docker CLI, argv list without a shell
                [DOCKER, "exec", name, "cypher-shell", "-u", "neo4j", "-p", password, "-f", "/seed/neo4j.cypher"],
                capture_output=True, text=True, check=False)
            if done.returncode == 0:
                break
            time.sleep(2)
        else:
            raise RuntimeError("neo4j did not come up")
        source = Source("con_g", "neo4j", {"uri": f"bolt://127.0.0.1:{port}", "user": "neo4j"},
                        {"password": password})
        conn = GraphConnector(source, limits=Limits(), policy=EgressPolicy.from_settings("", "127.0.0.1"))
        yield conn
        conn.close()
    finally:
        subprocess.run(  # NOSONAR(S4721) test-only docker CLI, argv list without a shell
            [DOCKER, "rm", "-f", name], capture_output=True, check=False)


def test_connection_and_schema(graph):
    checks = {c.id: c for c in graph.test()}
    assert all(c.ok for c in checks.values()), checks
    assert checks["schema"].detail == "节点 4 类 · 关系 3 类"
    schema = graph.schema()
    labels = {lab["name"]: lab for lab in schema["labels"]}
    assert set(labels) == {"HeatSource", "Pipe", "Valve", "Station"}
    assert labels["Pipe"]["count_estimate"] == 42 and "pipe_id" in labels["Pipe"]["properties"]
    rels = {r["type"]: r for r in schema["relationships"]}
    assert set(rels) == {"CONNECTS", "FEEDS", "SERVES"} and rels["SERVES"]["to"] == ["Station"]


def test_reads_only(graph):
    with pytest.raises(ConnectorFailure):
        graph.run("MATCH (n) DETACH DELETE n")
    with pytest.raises(ConnectorFailure):
        graph.run("CREATE (n:Pipe) RETURN n", guarded=False)
    rows = graph.run("MATCH (p:Pipe {station_no: 'S03'}) RETURN count(p) AS n").rows
    assert rows == [{"n": 12}]


def test_graph_mapping_and_query(graph):
    defs = [{"key": "Pipe", "aliases": [], "attributes": [], "relations": [{"label": "CONNECTS", "target": "Pipe"}]}]
    items = map_graph(defs, graph.schema())
    node = next(i for i in items if i["kind"] == "node")
    assert node["target"] == "(:Pipe)" and node["status"] == "auto"
    plan = build_cypher("Pipe", {**node, "properties": {"管段编号": "pipe_id", "站号": "station_no"}},
                        Args(filters={"站号": "S03"}, limit=50), "con_g")
    result = graph.run(plan.statement, plan.params, limit=50)
    assert len(result.rows) == 12 and result.rows[0]["站号"] == "S03"
