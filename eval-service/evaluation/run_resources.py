"""Identify Consumer workspaces and possibly overlapping Neo4j scopes before dispatch."""
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from .source_config import ontology_filter


@dataclass
class GraphRange:
    endpoint: tuple
    filters: dict = field(repr=False)
    writes: bool = False

    def conflicts(self, other):
        return (self.endpoint == other.endpoint
                and (self.writes or other.writes)
                and not any(other.filters[key] != value for key, value in self.filters.items() if key in other.filters))


@dataclass
class RunResources:
    package: tuple
    workspace: str
    graph: GraphRange | None
    comparison_id: str | None = None

    def conflict(self, other):
        same_cmp = bool(self.comparison_id and self.comparison_id == other.comparison_id)
        if self.package == other.package and not same_cmp:
            return 'package'
        if self.workspace and self.workspace == other.workspace:
            return 'workspace'
        if self.graph and other.graph and self.graph.conflicts(other.graph):
            return 'graph'
        return ''


def connection_config(store, source):
    if source.get('mode') != 'connection' or not source.get('connection'):
        return {}
    config = store.decrypt(source['connection'])
    return config if isinstance(config, dict) else {}


def configured_workspace(source, config):
    field = 'workspace_value' if source.get('provider') == 'neo4j' else 'evaluation_workspace_id'
    return str(config.get(field) or '')


def graph_range(source, config, workspace, package):
    if source.get('provider') != 'neo4j' or not config.get('uri'):
        return None
    url = urlsplit(config['uri'])
    endpoint = (url.hostname, url.port or 7687, (config.get('database') or 'neo4j').lower())
    filters = {}
    workspace_property = config.get('workspace_property') or 'd2o_workspace_id'
    if workspace:
        filters[workspace_property] = workspace
    if config.get('ontology_property'):
        filters[config['ontology_property']] = ontology_filter(config, package, source.get('import_data'))
    return GraphRange(endpoint, filters, bool(source.get('import_data')))


def run_resources(store, owner, run):
    source = run.get('source') or {}
    config = connection_config(store, source)
    package = run['package_ref']['ontology_id']
    configured = configured_workspace(source, config)
    binding = '' if source.get('independent_mapping') and not source.get('import_data') else configured
    workspace = (run.get('workspace_binding') or {}).get('id') or run.get('workspace') or binding
    graph = graph_range(source, config, configured or (workspace if config.get('workspace_property') != 'workspace_name' else ''), package)
    cmp_id = (run.get('comparison') or {}).get('id') or None
    return RunResources((owner, package), workspace, graph, cmp_id)
