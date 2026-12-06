/**
 * Sonara Migration (Phase 38): how automations treat a migration's imported data (`automation_policy`, decisions §9), as
 * the wizard's matching step and the approval offer it. Only what the person may choose is offered, as the server
 * checks it (`plans.validate_automation`): holding events back (`suppress`) or keeping them for a follow-up review
 * (`defer`) is anyone's choice; `allow_selected` names workflows you own (with `migration.manage`, any workflow you can
 * see); `allow_all` reaches every workflow, module and webhook, so it is offered only when approving, and only to people
 * with `migration.manage`. Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";
import type { AutomationPolicy, AutomationPolicyMode } from "./types";

export const AUTOMATION_LABELS: Record<AutomationPolicyMode, string> = {
  suppress: "Hold them back: nothing reacts to imported data",
  defer: "Hold them back and offer them for approval afterwards",
  allow_selected: "Let only the workflows I choose react",
  allow_all: "Let every automation react: workflows, modules and webhooks",
};

export interface WorkflowChoice {
  id: UUID;
  name: string;
}

/** The workflows a person may let react to imported data: their own, or every one they can see with `migration.manage`. */
export function selectableWorkflows(items: readonly { id: UUID; name: string; owner: { id: UUID } | null }[], userId: UUID | null | undefined, canManage: boolean): WorkflowChoice[] {
  return items.filter((w) => canManage || (userId !== null && userId !== undefined && w.owner?.id === userId)).map((w) => ({ id: w.id, name: w.name }));
}

/**
 * The modes offered: holding back and deferring always; choosing workflows when there are some to choose (or the plan
 * already names some); letting everything react only when approving, with `migration.manage`.
 */
export function automationModes({ canManage, atApproval, workflows, current }: { canManage: boolean; atApproval: boolean; workflows: number; current?: AutomationPolicyMode }): AutomationPolicyMode[] {
  const modes: AutomationPolicyMode[] = ["suppress", "defer"];
  if (workflows > 0 || current === "allow_selected") modes.push("allow_selected");
  if (atApproval && canManage) modes.push("allow_all");
  return modes;
}

/** Where the choice starts: the plan's policy when the person may choose it, else holding everything back. */
export function startingPolicy(policy: Partial<AutomationPolicy> | null | undefined, offered: readonly AutomationPolicyMode[]): AutomationPolicy {
  const mode = policy?.mode;
  if (!mode || !offered.includes(mode)) return { mode: "suppress" };
  return mode === "allow_selected" ? { mode, workflow_ids: [...(policy?.workflow_ids ?? [])] } : { mode };
}

/** What the server takes (`workflow_ids` only with `allow_selected`), or null while no workflow is chosen. */
export function policyBody(policy: AutomationPolicy): AutomationPolicy | null {
  if (policy.mode !== "allow_selected") return { mode: policy.mode };
  return policy.workflow_ids && policy.workflow_ids.length > 0 ? { mode: "allow_selected", workflow_ids: [...policy.workflow_ids] } : null;
}
