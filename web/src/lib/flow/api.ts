/** Sonara Flow (Phase 29): the `/api/v1/flow` client and its query keys. */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type {
  FlowApproval,
  FlowCatalog,
  FlowExecution,
  FlowExecutionState,
  FlowExecutionSummary,
  FlowFile,
  FlowGraph,
  FlowImportReview,
  FlowManualEntity,
  FlowNodeResult,
  FlowOptions,
  FlowPerson,
  FlowPublishResult,
  FlowScope,
  FlowShare,
  FlowTemplate,
  FlowValidation,
  FlowVersion,
  FlowVersionSummary,
  FlowWarning,
  FlowWebhookToken,
  FlowWorkflow,
  FlowWorkflowSummary,
} from "./types";

const enc = encodeURIComponent;
const base = "/flow";

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  const text = search.toString();
  return text ? `?${text}` : "";
}

export interface FlowRunRequest {
  entity_type?: FlowManualEntity;
  entity_id?: UUID;
  input?: Record<string, unknown>;
}

export interface FlowTestRequest {
  graph?: FlowGraph;
  /** Stands in for the trigger; `trigger_node_id` picks which trigger starts the test when there are several. */
  sample?: { entity_type?: FlowManualEntity | string; entity_id?: UUID; payload?: Record<string, unknown>; trigger_node_id?: string };
  approvals?: "approved" | "rejected";
}

export const flowApi = {
  catalog: () => api.get<FlowCatalog>(`${base}/nodes`),

  list: (params: { scope?: FlowScope | "all"; q?: string } = {}) => api.get<{ items: FlowWorkflowSummary[] }>(`${base}/workflows${query(params)}`),
  get: (id: UUID) => api.get<FlowWorkflow>(`${base}/workflows/${enc(id)}`),
  create: (body: { name: string; description?: string | null; scope: FlowScope; graph?: FlowGraph; options?: FlowOptions }) =>
    api.post<FlowWorkflow>(`${base}/workflows`, body),
  update: (id: UUID, body: { name?: string; description?: string | null; options?: FlowOptions; enabled?: boolean }) =>
    api.patch<FlowWorkflow>(`${base}/workflows/${enc(id)}`, body),
  saveDraft: (id: UUID, graph: FlowGraph, revision: number) =>
    api.put<{ revision: number; validation: FlowValidation }>(`${base}/workflows/${enc(id)}/draft`, { graph, revision }),
  validate: (id: UUID, graph: FlowGraph) => api.post<FlowValidation>(`${base}/workflows/${enc(id)}/validate`, { graph }),
  publish: (id: UUID) => api.post<FlowPublishResult>(`${base}/workflows/${enc(id)}/publish`),
  versions: (id: UUID) => api.get<{ items: FlowVersionSummary[] }>(`${base}/workflows/${enc(id)}/versions`),
  version: (id: UUID, number: number) => api.get<FlowVersion>(`${base}/workflows/${enc(id)}/versions/${number}`),
  duplicate: (id: UUID) => api.post<FlowWorkflow>(`${base}/workflows/${enc(id)}/duplicate`),
  remove: (id: UUID) => api.delete<void>(`${base}/workflows/${enc(id)}`),
  setShares: (id: UUID, shares: FlowShare[]) => api.put<FlowWorkflow>(`${base}/workflows/${enc(id)}/shares`, shares),
  suspend: (id: UUID) => api.post<FlowWorkflow>(`${base}/workflows/${enc(id)}/suspend`),
  resume: (id: UUID) => api.post<FlowWorkflow>(`${base}/workflows/${enc(id)}/resume`),
  warnings: (id: UUID) => api.get<{ items: FlowWarning[] }>(`${base}/workflows/${enc(id)}/warnings`),
  lastResults: (id: UUID) => api.get<{ nodes: Record<string, FlowNodeResult> }>(`${base}/workflows/${enc(id)}/last-results`),
  /** A new secret address for a published webhook trigger; the old one stops working. The token is shown only here. */
  regenerateWebhook: (id: UUID, nodeId: string) => api.post<FlowWebhookToken>(`${base}/workflows/${enc(id)}/webhooks/${enc(nodeId)}/token`),

  run: (id: UUID, body: FlowRunRequest = {}) => api.post<FlowExecution>(`${base}/workflows/${enc(id)}/run`, body),
  test: (id: UUID, body: FlowTestRequest = {}) => api.post<FlowExecution>(`${base}/workflows/${enc(id)}/test`, body),
  manual: (entityType: FlowManualEntity) => api.get<{ items: { id: UUID; name: string }[] }>(`${base}/manual${query({ entity_type: entityType })}`),
  /** People to choose in step settings (you included), by name; `ids` names people chosen earlier. */
  people: (params: { q?: string; ids?: string[] }, signal?: AbortSignal) =>
    api.get<{ items: FlowPerson[] }>(`${base}/people${query({ q: params.q, ids: params.ids?.join(",") })}`, { signal }),

  executions: (params: { workflow_id?: UUID; state?: FlowExecutionState; limit?: number; cursor?: string | null } = {}) =>
    api.get<{ items: FlowExecutionSummary[]; next_cursor: string | null }>(`${base}/executions${query(params)}`),
  execution: (id: UUID) => api.get<FlowExecution>(`${base}/executions/${enc(id)}`),
  cancel: (id: UUID) => api.post<FlowExecution>(`${base}/executions/${enc(id)}/cancel`),
  retry: (id: UUID) => api.post<FlowExecution>(`${base}/executions/${enc(id)}/retry`),

  approvals: (state: "pending" | "all" = "pending") => api.get<{ items: FlowApproval[] }>(`${base}/approvals${query({ state })}`),
  decide: (id: UUID, decision: "approve" | "reject", note?: string) => api.post<FlowApproval>(`${base}/approvals/${enc(id)}`, { decision, note }),

  exportFile: (id: UUID) => api.get<FlowFile>(`${base}/workflows/${enc(id)}/export`),
  importFile: (file: FlowFile) => api.post<{ workflow: FlowWorkflow; review: FlowImportReview }>(`${base}/import`, { file }),
  /** `configured`: whether the server reads a registry at all (Settings → Modules → Directory, or SONARA_REGISTRY_URL). */
  templates: () => api.get<{ items: FlowTemplate[]; configured?: boolean }>(`${base}/templates`),
  /** The new workflow (switched off, unpublished) with the same review as an import. */
  useTemplate: (id: string) => api.post<FlowWorkflow & { review: FlowImportReview }>(`${base}/templates/${enc(id)}/use`),
};

export const flowKeys = {
  all: ["flow"] as const,
  catalog: ["flow", "catalog"] as const,
  lists: ["flow", "workflows"] as const,
  list: (scope: string, q: string) => ["flow", "workflows", scope, q] as const,
  workflow: (id: UUID) => ["flow", "workflow", id] as const,
  versions: (id: UUID) => ["flow", "workflow", id, "versions"] as const,
  warnings: (id: UUID) => ["flow", "workflow", id, "warnings"] as const,
  lastResults: (id: UUID) => ["flow", "workflow", id, "last-results"] as const,
  executions: (workflowId: UUID | "all", state: string) => ["flow", "executions", workflowId, state] as const,
  execution: (id: UUID) => ["flow", "execution", id] as const,
  approvals: (state: string) => ["flow", "approvals", state] as const,
  manual: (entityType: string) => ["flow", "manual", entityType] as const,
  templates: ["flow", "templates"] as const,
  people: (q: string) => ["flow", "people", q] as const,
  peopleByIds: (ids: string) => ["flow", "people", "ids", ids] as const,
};
