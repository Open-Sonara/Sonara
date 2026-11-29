/**
 * Sonara Flow (Phase 29): who sees what. These only decide what the pages offer; the server checks every request
 * (`flow.use`, `flow.manage`, the workflow's `can_edit` / `can_run`).
 */
import type { User } from "@/lib/api/types";
import { isApiError } from "@/lib/api/errors";
import { hasAnyPermission, hasPermission } from "@/lib/auth/permissions";
import type { FlowScope, FlowSettings, FlowWorkflowSummary } from "./types";

type Who = Pick<User, "permissions"> | null | undefined;

/** Flow pages and navigation: people who may make workflows, or manage everyone's. */
export function canSeeFlow(user: Who): boolean {
  return hasAnyPermission(user, ["flow.use", "flow.manage"]);
}

/** Creating, duplicating, importing and running personal workflows. */
export function canUseFlow(user: Who): boolean {
  return hasPermission(user, "flow.use");
}

/** System workflows, everyone's workflows and executions. */
export function canManageFlow(user: Who): boolean {
  return hasPermission(user, "flow.manage");
}

/** The flow settings group (and so the server-wide state). */
export function canReadFlowSettings(user: Who): boolean {
  return hasAnyPermission(user, ["flow.manage", "system.manage"]);
}

/** The list's tabs: Mine (`personal`), Shared with me, System and Everyone's (`all`). */
export type FlowListTab = FlowScope | "all";

/** Mine and Shared with me for everyone who uses Flow; System and Everyone's for people who manage it. */
export function flowListTabs(user: Who): FlowListTab[] {
  const tabs: FlowListTab[] = [];
  if (canUseFlow(user) || canManageFlow(user)) tabs.push("personal", "shared");
  if (canManageFlow(user)) tabs.push("system", "all");
  return tabs;
}

/**
 * What a tab asks the server for, and which of the answers it shows. The server's `scope` filters on the workflow's
 * kind, so "Mine" reads everything visible and keeps what you own (personal, or shared by you), and "Shared with me"
 * leaves out the ones you shared yourself.
 */
export function listTabQuery(tab: FlowListTab, userId: string | undefined): { scope: FlowScope | "all"; keep: (w: Pick<FlowWorkflowSummary, "scope" | "owner">) => boolean } {
  if (tab === "personal") return { scope: "all", keep: (w) => w.scope !== "system" && Boolean(userId) && w.owner?.id === userId };
  if (tab === "shared") return { scope: "shared", keep: (w) => w.owner?.id !== userId };
  return { scope: tab, keep: () => true };
}

export function parseListTab(value: string | null | undefined, tabs: FlowListTab[]): FlowListTab {
  return tabs.includes(value as FlowListTab) ? (value as FlowListTab) : (tabs[0] ?? "personal");
}

/** The actions a workflow row offers, from the person's permissions and what the server says they may do. */
export interface RowActions {
  open: boolean;
  run: boolean;
  history: boolean;
  duplicate: boolean;
  export: boolean;
  share: boolean;
  options: boolean;
  suspend: boolean;
  remove: boolean;
  toggle: boolean;
}

export function workflowRowActions(user: (Who & { id?: string }) | null | undefined, w: Pick<FlowWorkflowSummary, "scope" | "owner" | "can_edit" | "can_run" | "version">): RowActions {
  const manage = canManageFlow(user);
  const owner = Boolean(user?.id && w.owner?.id === user.id);
  const system = w.scope === "system";
  const mayCreate = system ? manage : canUseFlow(user);
  // The owner and Flow administrators turn it on and off, suspend, share and delete it (the server's "admin" access).
  const administer = owner || manage;
  return {
    open: true,
    // Runs need a published version; the server also checks the trigger and the person's permissions.
    run: w.can_run && w.version !== null,
    history: true,
    duplicate: mayCreate,
    // Exports leave out secrets and stored ids, so anyone who can see the workflow may export it.
    export: true,
    // System workflows aren't shared: everyone with flow.manage already manages them.
    share: administer && !system,
    options: w.can_edit,
    suspend: administer,
    remove: administer,
    toggle: administer,
  };
}

/** The context menus' "Run workflow" submenu shows only for people with `flow.use` and when there's something to run. */
export function showRunSubmenu(user: Who, items: readonly unknown[] | undefined): boolean {
  return canUseFlow(user) && Boolean(items && items.length > 0);
}

export type FlowServerState = "on" | "off" | "suspended";

/** The server-wide state from the settings group: the emergency stop wins over "off". */
export function flowStateFromSettings(settings: Pick<FlowSettings, "enabled" | "suspended"> | null | undefined): FlowServerState | null {
  if (!settings) return null;
  if (settings.suspended) return "suspended";
  return settings.enabled ? "on" : "off";
}

/**
 * The server-wide state read from a refusal, for people who can't read the settings. Assumes the server answers
 * runs and changes while Flow is off with the code `flow_disabled`, and during an emergency stop with
 * `flow_suspended` (or says so in `details.reason`).
 */
export function flowStateFromError(error: unknown): Exclude<FlowServerState, "on"> | null {
  if (!isApiError(error)) return null;
  const reason = typeof error.details?.reason === "string" ? error.details.reason : null;
  const codes = [error.code, reason];
  if (codes.includes("flow_suspended")) return "suspended";
  if (codes.includes("flow_disabled")) return "off";
  return null;
}
