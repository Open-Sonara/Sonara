import { expect, type APIRequestContext, type Page } from "@playwright/test";

/** Sonara Flow e2e helpers: graphs, workflows made through the API, and runs followed through the API. */

export async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

export interface GraphNode {
  id: string;
  type: string;
  label: string | null;
  position: { x: number; y: number };
  config: Record<string, unknown>;
  group: null;
  disabled: boolean;
}

export function node(id: string, type: string, config: Record<string, unknown> = {}, label: string | null = null, x = 0, y = 0): GraphNode {
  return { id, type, label, position: { x, y }, config, group: null, disabled: false };
}

export function edge(source: string, target: string, sourcePort = "out") {
  return { id: `e_${source}_${target}`, source, source_port: sourcePort, target, target_port: "in" };
}

export function graph(nodes: GraphNode[], edges: ReturnType<typeof edge>[]) {
  // Laid out left to right so the canvas shows every step.
  return { schema: 1, nodes: nodes.map((n, i) => ({ ...n, position: { x: i * 300, y: n.position.y } })), edges, groups: [], notes: [], variables: [] };
}

export interface Workflow {
  id: string;
  name: string;
  enabled: boolean;
  suspended: boolean;
  scope: string;
  version: number | null;
  draft_revision: number;
  options: Record<string, unknown>;
  shares: { role: string | null; user_id: string | null; access: string }[];
  schedules: { node_id: string; next_run_at: string | null }[];
  webhooks: { node_id: string; configured: boolean }[];
}

export interface Execution {
  id: string;
  state: string;
  reason: string | null;
  trigger: { kind: string; label: string };
  steps: { node_id: string; state: string; simulated: boolean; port: string | null; output: unknown; wake_at: string | null; expires_at: string | null }[];
}

/** A workflow made through the API (disabled), optionally published and turned on. */
export async function createWorkflow(
  page: Page,
  name: string,
  body: { graph: unknown; scope?: string },
  { publish = false, enable = false }: { publish?: boolean; enable?: boolean } = {},
): Promise<Workflow> {
  const headers = { "X-CSRF-Token": await csrf(page) };
  const created = await page.request.post("/api/v1/flow/workflows", { data: { name, scope: body.scope ?? "personal", graph: body.graph }, headers });
  expect(created.status(), await created.text()).toBe(201);
  let workflow = (await created.json()) as Workflow;
  if (publish || enable) {
    const published = await page.request.post(`/api/v1/flow/workflows/${workflow.id}/publish`, { headers });
    expect(published.ok(), await published.text()).toBeTruthy();
    workflow = ((await published.json()) as { workflow: Workflow }).workflow;
  }
  if (enable) {
    const on = await page.request.patch(`/api/v1/flow/workflows/${workflow.id}`, { data: { enabled: true }, headers });
    expect(on.ok(), await on.text()).toBeTruthy();
    workflow = (await on.json()) as Workflow;
  }
  return workflow;
}

export async function getWorkflow(request: APIRequestContext, id: string): Promise<Workflow> {
  return (await (await request.get(`/api/v1/flow/workflows/${id}`)).json()) as Workflow;
}

export async function runWorkflow(page: Page, id: string, body: Record<string, unknown> = {}): Promise<Execution> {
  const response = await page.request.post(`/api/v1/flow/workflows/${id}/run`, { data: body, headers: { "X-CSRF-Token": await csrf(page) } });
  expect(response.ok(), await response.text()).toBeTruthy();
  return (await response.json()) as Execution;
}

export async function getExecution(request: APIRequestContext, id: string): Promise<Execution> {
  return (await (await request.get(`/api/v1/flow/executions/${id}`)).json()) as Execution;
}

/** Waits (polling the API) until the execution reaches `state`. */
export async function waitForState(request: APIRequestContext, id: string, state: string, timeout = 30_000): Promise<Execution> {
  await expect.poll(async () => (await getExecution(request, id)).state, { timeout, message: `execution ${id} should become ${state}` }).toBe(state);
  return getExecution(request, id);
}

export async function deleteWorkflow(page: Page, id: string | null | undefined) {
  if (id) await page.request.delete(`/api/v1/flow/workflows/${id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
}

/** A manual trigger (optionally on a kind of item) and an in-app notification after it. */
export function manualNotifyGraph(title: string, entity: "none" | "track" = "none", label = "Notify me") {
  return graph([node("start", "trigger.manual", { entity }), node("say", "action.notify.in_app", { title }, label)], [edge("start", "say")]);
}

/** Picks an option of a searchable select (the rule builder's trigger and action lists): named "label" or "label: value". */
export async function choose(page: Page, label: string, option: string) {
  await page.getByRole("button", { name: new RegExp(`^${label}(:|$)`) }).click();
  await page.getByRole("listbox", { name: label }).getByRole("option", { name: option, exact: true }).click();
}
