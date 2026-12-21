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
  | "list"
  /** A list of people (user ids, or templates that give one): a multi-person picker. */
  | "users"
  /** One of the person's external playlist subscriptions (Imports → Subscriptions). */
  | "subscription"
  | "storage_location"
  /** Sonara Collections (Phase 35): a collection the person can see, or a collection profile they can use. */
  | "collection"
  | "collection_profile"
  /** Sonara Quality (Phase 36): a quality profile the person can use (official, server or their own). */
  | "quality_profile"
  /** Sonara Watch (Phase 37): a release group of the shared catalog (owned or not), or one of the person's monitoring targets. */
  | "release_group"
  | "monitoring_target"
  /** Sonara Migration (Phase 38): one of the person's migration sources, or one of their migration jobs. */
  | "migration_source"
  | "migration_job"
  /** Sonara Vault (Phase 40): a backup policy, a backup destination, or a recovery point (vault.manage). */
  | "vault_policy"
  | "vault_destination"
  | "vault_recovery_point"
  /** Sonara Blend (Phase 42): a Blend the person is in. */
  | "blend"
  /** Sonara Insights (Phase 43): one of the person's own reports or dashboards. */
  | "insights_report"
  | "insights_dashboard"
  /** Sonara Visualizer (Phase 44): a preset's reference (`builtin:…`, `preset:…`), a collection of presets, lights. */
  | "visualizer_preset"
  | "visualizer_collection"
  | "visualizer_light";

/** Someone to choose in step settings (`GET /flow/people`). */
export interface FlowPerson {
  id: string;
  username: string;
  display_name: string;
}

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
  /**
   * The kind of item the field's values name (`playlist` for `track.playlist_ids`), so the condition builder can offer
   * a picker. Catalogues without `subject` used it for what the field reads (`track` for `track.title`).
   */
  entity: string | null;
  /** What the field reads (`track`, `listening`, `system`…). */
  subject?: string | null;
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
  /** Phase 43: reports, files, playlists and cards from Insights a day. */
  daily_insights?: number | null;
  concurrency?: number;
  retry?: { attempts: number; backoff_s: number };
  /** When an action fails and its `error` output isn't connected: end the run (default), or let other branches finish. */
  on_failure?: "stop" | "continue" | null;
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
  /** How many warnings `GET …/warnings` lists (possible loops, starts that loop prevention skipped). */
  warnings: number;
  /** Starts skipped by rate limits, cooldowns or loop prevention, counted since the workflow was made. */
  skipped_total?: number;
}

export interface FlowWarning {
  kind: string;
  message: string;
  /** `name` is null for another person's workflow you can't see. */
  workflows: { id: UUID; name: string | null }[];
}

/** A published webhook trigger. Its token is shown only once: after publishing, or when a new address is made. */
export interface FlowWebhookInfo {
  node_id: string;
  configured: boolean;
  /** Requests must be signed (the trigger has a signing secret). */
  signed: boolean;
  created_at: ISODateTime | null;
}

/** A webhook address with its token, as publishing and "new address" return it. Never shown again. */
export interface FlowWebhookToken {
  node_id: string;
  token: string;
  /** Absolute when the server knows its public address (SONARA_PUBLIC_URL), otherwise `/api/v1/flow/hooks/<token>`. */
  url: string;
}

export interface FlowScheduleInfo {
  node_id: string;
  next_run_at: ISODateTime | null;
  last_run_at: ISODateTime | null;
}

export interface FlowWorkflow extends Omit<FlowWorkflowSummary, "warnings"> {
  draft: FlowGraph;
  draft_revision: number;
  draft_updated_at: ISODateTime | null;
  draft_updated_by: { id: UUID; name: string } | null;
  published: FlowGraph | null;
  options: FlowOptions;
  shares: FlowShare[];
  warnings: FlowWarning[];
  webhooks: FlowWebhookInfo[];
  schedules: FlowScheduleInfo[];
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface FlowPublishResult {
  version: number;
  workflow: FlowWorkflow;
  /** Webhook triggers that got an address with this version; each token is shown only here. */
  webhooks: FlowWebhookToken[];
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
  created_at?: ISODateTime;
  /** Skipped starts folded into this row (at most one skipped row per workflow per minute). */
  skip_count?: number;
  dry_run?: boolean;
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
  /** While waiting: when a Wait wakes, a Wait Until checks again, or a failed step is tried again. */
  wake_at: ISODateTime | null;
  /** While waiting: when an approval expires, or a Wait Until gives up. */
  expires_at: ISODateTime | null;
  /** The output the step finished on (`out`, `true`, `case:rock`…). */
  port?: string | null;
  /** While an approval step waits: its approval. */
  approval_id?: string | null;
  /** Waiting to be tried again after a failure. */
  retrying?: boolean;
}

/** An execution this one started (a sub-workflow, or "Run another workflow"). */
export interface FlowChildExecution {
  id: UUID;
  workflow: { id: UUID; name: string };
  state: FlowExecutionState;
}

export interface FlowExecution extends FlowExecutionSummary {
  correlation_id: string;
  parent_execution_id: UUID | null;
  steps: FlowStep[];
  variables: Record<string, unknown>;
  children: FlowChildExecution[];
  action_count?: number;
  running_ms?: number | null;
  started_by?: { id: UUID; name: string } | null;
  event_id?: string | null;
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
  state: FlowApprovalState;
  decided_by: { id: UUID; name: string } | null;
  decided_at: ISODateTime | null;
  note: string | null;
  /** People with this permission decide; null when named people do. */
  permission?: string | null;
}

export type FlowApprovalState = "pending" | "approved" | "rejected" | "expired" | "cancelled";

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
  author?: string | null;
  version?: string | null;
  /** False when no release works with this server's version. */
  compatible?: boolean;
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
  /** Phase 43: reports, files, playlists and cards from Insights a day, for each workflow. */
  daily_insights: number;
  history_days: number;
}

export type FlowManualEntity = "track" | "album" | "artist" | "playlist";
