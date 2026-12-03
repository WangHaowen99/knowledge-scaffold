// Card shapes of contract ontology-agent/v1 §6. Fields are read defensively: a missing field shows as empty.

export interface CardAction {
  id: string;
  label?: string;
  enabled?: boolean;
}

export interface Card<S = Record<string, unknown>> {
  card_id: string;
  run_id: string;
  type: string;
  rev: number;
  state: S;
  actions: CardAction[];
}

export interface SourceDoc {
  kind?: 'kb' | 'upload' | 'table';
  kb_id?: string;
  doc_id?: string;
  title?: string;
  kb_name?: string;
  folder?: string;
  page?: number;
  locator?: string;
}

/** 出处项 (ontology-package/v1 §6) */
export interface Provenance {
  anchor?: string;
  quote?: string;
  doc?: SourceDoc;
  resolvable?: boolean;
}

export interface MaterialAnalysis {
  t?: string;
  summary?: string;
  done?: boolean;
  groups?: Array<{ name: string; used: number; total: number }>;
}

export interface QuestionState {
  t?: string;
  title?: string;
  background?: string;
  cite?: Provenance;
  options?: Array<{ id: string; label: string; recommended?: boolean }>;
  selected?: string;
  answered?: boolean;
  /** nobody answered and the engine dropped the question */
  withdrawn?: boolean;
}

export interface CheckState {
  t?: string;
  passed?: boolean;
  items?: Array<{ id: string; label: string; status: 'ok' | 'warn' | 'fail'; value?: string; blocking?: boolean }>;
}

export type Counts = Partial<Record<'objects' | 'operations' | 'rules' | 'metrics', number>>;

export interface PublishState {
  t?: string;
  /** not in §6.3 yet; without it the package of the conversation is used */
  package_id?: string;
  version?: string;
  counts?: Counts;
  delta?: Counts;
  published?: boolean;
  /** what this version changes; shape varies by sender, read through changeRows */
  changes?: unknown;
  /** rows in all, when `changes` lists only the first of them */
  changes_total?: number;
  /** the 「查看变更」 action was taken (onto-hub keeps the list open after a reload) */
  changes_open?: boolean;
}

export interface PublishedLine {
  t?: string;
  package_id?: string;
  version?: string;
  default_for_new?: boolean;
}

export interface OpenPackageState {
  t?: string;
  package?: string | { id?: string; name?: string };
  version?: string;
  objects?: number;
  done?: boolean;
}

export interface LogLine {
  status: 'ok' | 'warn';
  text: string;
  result?: string;
  t?: string;
}

export interface DatasourceSetup {
  t?: string;
  objects?: string[];
  connector?: { id?: string; name?: string; type?: string };
  mode?: null | 'ai' | 'manual';
  log?: LogLine[];
  ready?: boolean;
  confirmed?: boolean;
  summary?: string;
}

export interface StepItem {
  kind?: string;
  label: string;
  target?: string;
  result?: string;
  state?: 'running' | 'done' | 'failed';
  t0?: string;
  t1?: string;
}

export interface StepsState {
  t?: string;
  items?: StepItem[];
}

export type NodeType = 'object' | 'operation' | 'rule' | 'metric';

export interface PathNode {
  id: string;
  no?: number;
  label: string;
  type?: NodeType;
  value?: string;
  t?: string;
}

export interface ReasoningPath {
  t?: string;
  nodes?: PathNode[];
  edges?: Array<{ from: string; to: string; label?: string }>;
  context_nodes?: Array<{ id: string; label: string; type?: NodeType }>;
}

export interface Cite {
  kind: 'data' | 'script' | 'rule' | 'source';
  label: string;
  evidence_id?: string;
  /** a source's file type (pdf, doc, xls…); the label has no extension */
  file?: string;
}

export interface AnswerBlock {
  kind: 'p' | 'b' | 'li';
  text: string;
  cites?: Cite[];
}

export interface AnswerState {
  t?: string;
  blocks?: AnswerBlock[];
  streaming?: boolean;
}

export interface EvidenceNode {
  evidence_id?: string;
  kind: 'calc' | 'query' | 'rule' | 'source';
  title: string;
  sub?: string;
}

export interface EvidenceChain {
  t?: string;
  package_version?: string | null;
  data_as_of?: string | null;
  rows?: Array<{ conclusion: { title: string; sub?: string }; middle?: EvidenceNode[]; leaves?: EvidenceNode[] }>;
}

// ---- evidence details (§6.4) ----

export interface QueryEvidence {
  kind: 'query';
  connector?: { name?: string; type?: string };
  generated_by?: string;
  account?: string;
  elapsed_ms?: number;
  queries?: Array<{
    title?: string; statement?: string; language?: 'sql' | 'cypher'; columns?: string[];
    rows?: unknown[][]; row_count?: number; highlight_column?: string; note?: string;
  }>;
}

export interface CalcEvidence {
  kind: 'calc';
  /** the drawer's head as onto-hub words it, e.g. 「失水率计算.md · 本地运行」 */
  title?: string;
  script?: { path?: string; package_version?: string };
  elapsed_ms?: number;
  exit_code?: number;
  input?: unknown;
  output?: unknown;
  /** how the script actually ran (consumer-agent/v1 §7 `effective`); `reason` says why it did not go to the sandbox */
  sandbox?: { network?: boolean | string; files?: string; timeout_s?: number; mode?: string; reason?: string };
  source?: string;
}

export interface SourceEvidence {
  kind: 'source';
  doc?: SourceDoc;
  page_text?: Array<{ kind: 'h3' | 'h4' | 'p'; text: string; highlight?: boolean }>;
  /** the page's running head: the document on the left, its chapter on the right */
  header?: { title?: string; section?: string };
  footer?: string;
  open_link?: string;
}

export interface RuleEvidence {
  kind: 'rule';
  entry_id?: string;
  title?: string;
  summary?: string;
  path?: string;
  version?: string;
}

export type Evidence = QueryEvidence | CalcEvidence | SourceEvidence | RuleEvidence;
