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

export type FlowListTab = FlowScope;

/** Mine and Shared with me for everyone who uses Flow, System for people who manage it. */
export function flowListTabs(user: Who): FlowListTab[] {
  const tabs: FlowListTab[] = [];
  if (canUseFlow(user) || canManageFlow(user)) tabs.push("personal", "shared");
  if (canManageFlow(user)) tabs.push("system");
  return tabs;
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
  return {
    open: true,
    // Runs need a published version; the server also checks the trigger and the person's permissions.
    run: w.can_run && w.version !== null,
    history: true,
    duplicate: mayCreate,
    // Exports leave out secrets and stored ids, so anyone who can see the workflow may export it.
    export: true,
    share: owner || manage,
    options: w.can_edit,
    suspend: w.can_edit || manage,
    remove: owner || manage,
    toggle: w.can_edit,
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
