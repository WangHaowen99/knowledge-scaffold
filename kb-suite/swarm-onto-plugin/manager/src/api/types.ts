// Shapes of contracts/ontology-package/v1 (onto-hub) and contracts/ontology-data/v1 (onto-data)
// as this page reads them. Fields are only ever added by the services, so every
// field the page does not strictly need is optional and read defensively.

export type EntryType = 'object' | 'operation' | 'rule' | 'metric' | 'script';
export type Role = 'owner' | 'builder' | 'asker';

export type Counts = {
  objects: number; relations: number; operations: number; rules: number; metrics: number; scripts: number;
};

export type Health = {
  provenance?: { with: number; total: number } | null;
  mapping?: { mapped: number; total: number; pending?: number; skipped?: number } | null;
  eval?: { score: number; cases: number; failed?: number; at?: string; previous?: number | null } | null;
};

// ontology-package/v1 §3
export type PackageSummary = {
  id: string;
  name: string;
  description?: string;
  status: 'building' | 'draft' | 'published';
  current_version: string | null;
  latest_version: string | null;
  versions_count?: number;
  counts?: Partial<Counts> | null;
  building?: { run_id?: string; progress?: Record<string, unknown> | null } | null;
  extends?: { package_id: string; version?: string } | null;
  access?: { role: Role | null } | null;
};

export type PackageDetail = PackageSummary & { settings?: PackageSettings; revision?: string };

export type VersionInfo = {
  version: string;
  kind: 'release' | 'revision';
  parent?: string | null;
  origin?: Record<string, unknown> | null;
  created_at: string;
  created_by?: { id: string; name?: string } | null;
  digest?: string;
  is_current: boolean;
  counts?: Partial<Counts> | null;
  health?: Health | null;
};

// §4
export type Todo = { kind: 'no_provenance' | 'unmapped_objects' | 'pending_mappings' | string; count: number; goto: string };
export type DiffChange = { op: 'add' | 'modify' | 'remove'; type: EntryType; key: string; title: string; summary?: string };
export type SourceItem =
  | { kind: 'kb'; kb_id?: string; name: string; documents?: number }
  | { kind: 'upload'; name: string; documents?: number }
  | { kind: 'connector'; connector_id?: string; name: string; tables?: number };

export type Overview = {
  counts: Partial<Counts>;
  health: Health;
  todos: Todo[];
  usage: {
    locked_sessions: number;
    questions_7d: number[];
    questions_7d_total: number;
    agents: { id: string; name: string }[];
  };
  eval: { score: number; cases: number; at?: string; previous?: number | null; failed?: number; id?: string } | null;
  diff: { against: string | null; changes: DiffChange[]; total: number } | null;
  sources: SourceItem[];
};

// §5
export type GraphNode = { id: string; type: EntryType; key: string; label: string; attributes_count?: number; hop?: 0 | 1 | 2 };
export type GraphEdge = { source: string; target: string; kind: 'relation' | 'reference'; label?: string; direction?: 'out' | 'in' };
export type Graph = { nodes: GraphNode[]; edges: GraphEdge[] };

export type AttributeMapping = {
  connector_id?: string; connector_name?: string; table: string | null; column: string | null; status?: MappingStatus;
};
export type EntryAttribute = { key: string; name?: string; type?: string; unit?: string; mapping: AttributeMapping | null };
export type EntryRef = { id: string; type: EntryType; title: string };
export type EntryDetail = {
  id: string;
  type: EntryType;
  key: string;
  title: string;
  path: string;
  aliases?: string[];
  summary?: string;
  attributes?: EntryAttribute[];
  relations?: { label: string; target: string; direction: 'out' | 'in'; join?: string }[];
  referenced_by?: EntryRef[];
  uses?: EntryRef[];
  sources?: Provenance[];
};

export type FileNode = { path: string; kind: 'dir' | 'file'; size?: number; count?: number };

export type SearchHit = { kind?: 'entry' | 'file'; id?: string; type?: EntryType; title: string; path?: string; snippet?: string };

// §6
export type ProvenanceDoc = {
  kind: 'kb' | 'upload' | 'table';
  // null when the material was never tied to a knowledge base document (kb_name, folder and title still say which)
  kb_id?: string | null;
  doc_id?: string | null;
  title: string;
  kb_name?: string | null;
  folder?: string | null;
  page?: number | null;
  locator?: string | null;
  connector_id?: string;
};
export type Provenance = { anchor: string; quote?: string; doc: ProvenanceDoc; resolvable?: boolean };

export type LineageGroup = {
  id: string;
  kind: 'kb' | 'upload' | 'connector';
  name: string;
  /** a knowledge base group whose documents are tied to ids */
  kb_id?: string | null;
  documents?: number;
  tables?: number;
  items: { id: string; title: string; kind?: string }[];
};
export type LineageEntryRow = { id: string; title: string; sources_count?: number; type?: EntryType };
export type LineageEntryGroup = { type: EntryType; count: number; entries: LineageEntryRow[] };
export type Lineage = {
  sources: LineageGroup[];
  entries: LineageEntryGroup[];
  no_provenance: { count: number; entries: LineageEntryRow[] };
  links: { source_doc: string; entry_id: string }[];
};
export type LineageDetail = {
  entry: EntryRef & { path?: string };
  summary?: string;
  sources: Provenance[];
  history: { version: string; note: string }[];
};

// §7
export type Diff = { against: string; changes: DiffChange[]; total: number };

// §8
export type Member = { type: 'user' | 'group'; id: string; name: string; role: Role; size?: number };
export type Access = { owner: string; members: Member[]; tenant_read?: boolean };
export type PackageSettings = {
  default_version: string | null;
  // `set` is write-only: an imported question set (evaluation service format)
  eval: { set_id: string | null; cases?: number; auto_before_publish: boolean; set?: { cases: EvalCase[] } };
};

// §9
export type Evaluation = { id: string; state: string; score?: number; cases?: number; passed?: number; partial?: number; failed?: number; at?: string };
export type Failure = {
  case_id: string; question: string; expected?: string; actual?: string; verdict?: string; reason?: string;
  category?: 'knowledge' | 'usage' | 'data';
};
// §9 (integration branch): optimisation is prepared by onto-hub, then started through the plugin
export type RsiSpec = {
  name: string;
  target_agent: string;
  package: { id: string; version: string };
  dataset: { cases: { case_id: string; input: string; reference?: { answer?: string } }[] };
};
export type Optimization = { id?: string; routed: { modeling: number; mapping: number }; rsi: (RsiSpec & { optimization_id?: string }) | null };
// GET /v1/packages/{pid}/optimizations?version= (ontology-package/v1 §9): the RSI task is recorded by the plugin
export type OptimizationRecord = { id: string; version: string; routed?: { modeling: number; mapping: number }; rsi?: { task_id?: string; adopted?: boolean } | null };
// plugin.kb_onto.rsi_status
export type RsiStatus = { task_id: string; state: string; iteration?: number; max_iterations?: number; best_score?: number; baseline?: number; failure_reason?: string };
export type EvalCase = { question: string; reference?: string; execution_mode?: string };

// ontology-data/v1 §3
export type ConnectorField = {
  key: string; label: string; required?: boolean; secret?: boolean;
  input?: 'text' | 'number' | 'password' | 'switch'; placeholder?: string;
};
export type ConnectorType = { type: string; label: string; kind: 'relational' | 'graph'; fields: ConnectorField[] };
export type Connector = {
  id: string;
  name: string;
  type: string;
  config?: Record<string, unknown>;
  status?: 'connected' | 'error' | 'untested';
  created_by?: { id: string; name?: string } | string | null;
  used_by?: { package_id: string; name: string; objects_mapped?: number }[];
};
export type ConnectorTest = {
  ok: boolean;
  elapsed_ms?: number;
  checks?: { id: string; ok: boolean; detail?: string }[];
  summary?: string;
};
export type AutofillLog = { status: 'ok' | 'warn'; text: string; result?: string };
export type Autofill = {
  type: string;
  config: Record<string, unknown>;
  log: AutofillLog[];
  schema_preview?: Record<string, unknown> | null;
};
export type SchemaColumn = { name: string; type?: string; comment?: string; nullable?: boolean };
export type SchemaTable = { name: string; comment?: string; row_estimate?: number; primary_key?: string[]; columns: SchemaColumn[] };
export type ConnectorSchema = { tables?: SchemaTable[]; labels?: { name: string }[]; relationships?: { type: string }[] };
export type Sample = { columns?: string[]; rows: Record<string, unknown>[] };

// ontology-data/v1 §4
export type MappingStatus = 'auto' | 'pending' | 'confirmed' | 'manual' | 'skipped' | 'missing';
export type JoinSpec = {
  from: string[];
  to: string[];
  confidence?: number;
  status?: MappingStatus;
  label?: string;
  candidates?: { from: string[]; to: string[]; confidence?: number; label?: string }[];
};
export type MappingTable = {
  name: string;
  label?: string;
  role: 'primary' | 'detail';
  grain?: string;
  pick?: 'latest' | 'series' | string;
  order_by?: string;
  join?: JoinSpec;
  draft?: boolean;
};
export type MappingAttribute = {
  key: string;
  table: string | null;
  column: string | null;
  status: MappingStatus;
  confidence?: number;
  candidates?: { table: string; column: string; confidence?: number; reason?: string }[];
  draft?: boolean;
};
export type MappingNote = { status: 'ok' | 'warn'; text: string };
export type MappingObject = {
  key: string;
  connector_id: string | null;
  origin?: 'chat' | 'ai' | 'manual';
  configured_at?: string | null;
  identity?: string;
  tables: MappingTable[];
  attributes: MappingAttribute[];
  notes?: MappingNote[];
};
export type MappingRelation = {
  source: string; label: string; target: string;
  join: { from: string[]; to: string[] };
  confidence?: number; status?: MappingStatus;
};
export type GraphMappingItem = { object: string; part?: string; target: string; kind: 'node' | 'relationship' | string; confidence?: number };
export type DataSuggestion = { kind: 'relational' | 'graph'; type?: string; name: string; reason?: string; objects?: string[] };
export type Mapping = {
  package_id: string;
  version: string;
  rev: number;
  draft: { edits: number; base_rev: number } | null;
  summary: {
    attributes: { mapped: number; total: number };
    objects: { configured: number; total: number };
    pending?: number;
    missing?: number;
  };
  objects: MappingObject[];
  relations: MappingRelation[];
  graph: { connector_id: string; items: GraphMappingItem[] }[];
  log: { at: string; by?: { id: string; name?: string }; origin?: string; text: string }[];
  suggestions?: DataSuggestion[];
};
export type MappingOp =
  | { op: 'set_join'; object: string; table: string; join: { from: string[]; to: string[] } }
  | { op: 'set_attribute'; object: string; attribute: string; table: string; column: string }
  | { op: 'confirm'; object: string; attribute?: string; table?: string }
  | { op: 'skip'; object: string; attribute: string }
  | { op: 'remove'; object: string };
export type MappingPatchResult = { rev: number; draft: Mapping['draft']; applied: { op: string; to: 'current' | 'draft' }[] };

export type TestProblem = { kind: 'fanout' | 'empty' | 'type' | 'error'; detail?: string };
export type TestResult = {
  object: string;
  ok: boolean;
  rows: Record<string, unknown>[];
  row_count: number;
  columns: { name: string; table?: string }[];
  elapsed_ms?: number;
  query_id?: string;
  problems?: TestProblem[];
  summary?: string;
};
export type MappingTest = { results: TestResult[]; sample_label?: string; sample_at?: string };

export type JobStepId = 'read_schema' | 'map_objects' | 'map_attributes' | 'find_joins' | 'test';
export type JobEvent =
  | { event: 'step'; data: { id: JobStepId; state: 'running' | 'done' | 'failed'; result?: string } }
  | { event: 'log'; data: { status: 'ok' | 'warn'; text: string; result?: string } }
  | { event: 'finished'; data: { summary?: string } };
