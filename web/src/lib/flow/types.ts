/**
 * Sonara Flow (Phase 29): the shapes of the `/api/v1/flow` API. Both the editor and the rest of the Flow pages use
 * these; the server is the source of truth (docs/API.md, "Sonara Flow").
 */
import type { ISODateTime, UUID } from "@/lib/api/types";

// --- graph -------------------------------------------------------------------------------------------------------

export interface FlowPoint {
  x: number;
  y: number;
}

export interface FlowNode {
  id: string;
  type: string;
  label: string | null;
  position: FlowPoint;
  config: Record<string, unknown>;
  group: string | null;
  disabled: boolean;
}

export interface FlowEdge {
  id: string;
  source: string;
  source_port: string;
  target: string;
  target_port: string;
}

export interface FlowGroup {
  id: string;
  label: string;
  collapsed: boolean;
  position: FlowPoint;
  size: { w: number; h: number };
}

export interface FlowNote {
  id: string;
  text: string;
  position: FlowPoint;
  size: { w: number; h: number };
}

export type FlowValueType = "text" | "number" | "boolean" | "date" | "duration" | "bytes" | "list" | "enum" | "object";

export interface FlowVariable {
  name: string;
  type: FlowValueType;
  value: unknown;
  description: string | null;
}

export interface FlowGraph {
  schema: 1;
  nodes: FlowNode[];
  edges: FlowEdge[];
  groups: FlowGroup[];
  notes: FlowNote[];
  variables: FlowVariable[];
}

export const EMPTY_GRAPH: FlowGraph = { schema: 1, nodes: [], edges: [], groups: [], notes: [], variables: [] };

// --- conditions --------------------------------------------------------------------------------------------------

export type FlowOperator =
  | "eq"
  | "ne"
  | "contains"
  | "not_contains"
  | "starts_with"
  | "ends_with"
  | "gt"
  | "lt"
  | "gte"
  | "lte"
  | "between"
  | "exists"
  | "not_exists"
  | "empty"
  | "not_empty"
  | "matches"
  | "in_last"
  | "not_in_last";

/** A comparison; `field` is a catalogue field id or `expr:<expression>`. `value` may hold templates. */
export interface FlowComparison {
  field: string;
  op: FlowOperator;
  value?: unknown;
}

export type FlowCondition = FlowComparison | { all: FlowCondition[] } | { any: FlowCondition[] } | { not: FlowCondition };

// --- node catalogue ----------------------------------------------------------------------------------------------

export type FlowNodeCategory = "trigger" | "condition" | "action" | "logic" | "transform" | "variable" | "delay" | "approval" | "subflow";

export type FlowFieldType =
  | "text"
  | "textarea"
  | "number"
  | "boolean"
  | "select"
  | "multiselect"
  | "duration"
  | "cron"
  | "datetime"
  | "template"
  | "condition"
  | "track"
  | "album"
  | "artist"
  | "playlist"
  | "playlist_folder"
  | "user"
  | "role"
  | "library_root"
  | "device"
  | "genre"
  | "mood"
  | "version_type"
  | "event"
  | "workflow"
  | "notification_webhook"
  | "variable_name"
  | "key_value"
  | "list";

export interface FlowFieldOption {
  value: string;
  label: string;
}

export interface FlowField {
  key: string;
  label: string;
  type: FlowFieldType;
  required: boolean;
  expressions: boolean;
  help: string | null;
  default: unknown;
  options: FlowFieldOption[] | null;
  min: number | null;
  max: number | null;
  placeholder: string | null;
  /** Never returned with a value: the server sends "__set__" when one is stored. */
  secret: boolean;
  show_if: { field: string; equals: unknown } | null;
}

export interface FlowPort {
  id: string;
  label: string;
  optional?: boolean;
}

export interface FlowProduced {
  path: string;
  type: FlowValueType;
  label: string;
}

export interface FlowNodeType {
  type: string;
  category: FlowNodeCategory;
  group: string;
  label: string;
  description: string;
  icon: string | null;
  inputs: string[];
  outputs: FlowPort[];
  fields: FlowField[];
  produces: FlowProduced[];
  permission: string | null;
  scopes: FlowScope[];
  destructive: boolean;
  idempotent: boolean;
  emits: string[];
  available: boolean;
  unavailable_reason: string | null;
  module: { id: string; name: string; version: string } | null;
  dry_run: "simulated" | "safe" | "skipped";
}

export interface FlowCatalogField {
  id: string;
  label: string;
  group: string;
  type: FlowValueType;
  operators: FlowOperator[];
  entity: string | null;
  options?: FlowFieldOption[];
}

export interface FlowCatalog {
  nodes: FlowNodeType[];
  fields: FlowCatalogField[];
  operators: Partial<Record<FlowValueType, FlowOperator[]>>;
  filters: string[];
}

// --- workflows ---------------------------------------------------------------------------------------------------

export type FlowScope = "personal" | "shared" | "system";
export type FlowOrigin = "user" | "template" | "import" | "registry";
export type FlowAccess = "view" | "run" | "edit";

export interface FlowProblem {
  node_id: string | null;
  field: string | null;
  message: string;
  position?: number | null;
}

export interface FlowValidation {
  errors: FlowProblem[];
  warnings: FlowProblem[];
}

export type FlowExecutionState =
  | "pending"
  | "running"
  | "waiting"
  | "awaiting_approval"
  | "completed"
  | "partial"
  | "failed"
  | "cancelled"
  | "timed_out"
  | "skipped";

export type FlowStepState = "pending" | "running" | "waiting" | "completed" | "failed" | "skipped" | "cancelled";

export interface FlowOptions {
  cooldown_s?: number;
  max_runs_per_hour?: number | null;
  chain_events?: boolean | null;
  timeout_minutes?: number | null;
  max_actions?: number | null;
  daily_acquisitions?: number | null;
  concurrency?: number;
  retry?: { attempts: number; backoff_s: number };
}

export interface FlowShare {
  user_id?: UUID | null;
  role?: string | null;
  access: FlowAccess;
  /** Display name of the user or role (server-filled). */
  name?: string;
}

export interface FlowWorkflowSummary {
  id: UUID;
  name: string;
  description: string | null;
  scope: FlowScope;
  owner: { id: UUID; name: string } | null;
  enabled: boolean;
  suspended: boolean;
  suspended_reason: string | null;
  has_draft_changes: boolean;
  version: number | null;
  trigger_summary: string | null;
  last_execution: { id: UUID; state: FlowExecutionState; started_at: ISODateTime } | null;
  runs_24h: number;
  failures_24h: number;
  can_edit: boolean;
  can_run: boolean;
  origin: FlowOrigin;
}

export interface FlowWarning {
  kind: string;
  message: string;
  workflows: { id: UUID; name: string }[];
}

export interface FlowWorkflow extends FlowWorkflowSummary {
  draft: FlowGraph;
  draft_revision: number;
  draft_updated_at: ISODateTime | null;
  published: FlowGraph | null;
  options: FlowOptions;
  shares: FlowShare[];
  warnings: FlowWarning[];
}

export interface FlowVersionSummary {
  number: number;
  created_at: ISODateTime;
  created_by: { id: UUID; name: string } | null;
}

export interface FlowVersion extends FlowVersionSummary {
  graph: FlowGraph;
}

// --- executions --------------------------------------------------------------------------------------------------

export interface FlowExecutionSummary {
  id: UUID;
  workflow: { id: UUID; name: string };
  version: number;
  state: FlowExecutionState;
  reason: string | null;
  test: boolean;
  trigger: { kind: string; label: string };
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  duration_ms: number | null;
  steps_total: number;
  steps_failed: number;
  depth: number;
}

export interface FlowStep {
  id: UUID;
  node_id: string;
  node_type: string;
  label: string;
  state: FlowStepState;
  attempt: number;
  item_index: number | null;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  duration_ms: number | null;
  output: unknown;
  error: { code: string; message: string } | null;
  simulated: boolean;
}

export interface FlowExecution extends FlowExecutionSummary {
  correlation_id: string;
  parent_execution_id: UUID | null;
  steps: FlowStep[];
  variables: Record<string, unknown>;
}

export interface FlowNodeResult {
  state: FlowStepState;
  at: ISODateTime;
  summary: string | null;
}

export interface FlowApproval {
  id: UUID;
  execution_id: UUID;
  workflow: { id: UUID; name: string };
  node_label: string;
  message: string | null;
  requested_at: ISODateTime;
  expires_at: ISODateTime | null;
  can_decide: boolean;
}

// --- import, export, templates -----------------------------------------------------------------------------------

export interface FlowFile {
  format: "sonara-flow";
  format_version: 1;
  name: string;
  description: string | null;
  version: string;
  author: string | null;
  min_sonara: string | null;
  scope: "personal" | "system";
  graph: FlowGraph;
  options: FlowOptions;
  requires: { permissions: string[]; modules: { id: string; version: string }[] };
}

export interface FlowImportReview {
  permissions: string[];
  destructive: { node_id: string; label: string; message: string }[];
  external: { node_id: string; label: string; message: string }[];
  modules_missing: { id: string; version: string }[];
  needs_setup: { node_id: string; field: string }[];
}

export interface FlowTemplate {
  id: string;
  name: string;
  description: string | null;
  source: "official" | "registry";
  tags: string[];
  requires: { permissions: string[]; modules: { id: string; version: string }[] };
  signed: boolean;
}

// --- settings ----------------------------------------------------------------------------------------------------

export interface FlowSettings {
  enabled: boolean;
  suspended: boolean;
  max_concurrent: number;
  max_depth: number;
  max_actions: number;
  max_minutes: number;
  max_runs_per_hour: number;
  chain_events: boolean;
  max_loop_items: number;
  daily_acquisitions: number;
  history_days: number;
}

export type FlowManualEntity = "track" | "album" | "artist" | "playlist";
