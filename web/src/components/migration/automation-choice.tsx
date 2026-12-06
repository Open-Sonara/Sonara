"use client";

/**
 * Sonara Migration (Phase 38): the choice of what automations may do with a migration's imported data, in the wizard's
 * matching step and when approving (the server takes it in both places). Only what the person may choose is offered
 * (`lib/migration/automation-choice.ts`); chosen workflows are listed by name.
 */
import { useQuery } from "@tanstack/react-query";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { ListSkeleton } from "@/components/ui/states";
import { hasPermission } from "@/lib/auth/permissions";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { AUTOMATION_LABELS, automationModes, selectableWorkflows } from "@/lib/migration/automation-choice";
import type { AutomationPolicy } from "@/lib/migration/types";
import { useCanManage } from "./shared";

const WHY = "Imported playlists, likes and plays could otherwise start workflows, notifications and downloads. Imported listening history never does.";

export function AutomationChoice({ value, onChange, atApproval }: { value: AutomationPolicy; onChange: (next: AutomationPolicy) => void; atApproval: boolean }) {
  const user = useCurrentUser();
  const canManage = useCanManage();
  const flow = hasPermission(user, "flow.use");
  const list = useQuery({ queryKey: flowKeys.list("all", ""), queryFn: () => flowApi.list({ scope: "all" }), enabled: flow, retry: false, staleTime: 60_000 });
  const workflows = selectableWorkflows(list.data?.items ?? [], user?.id, canManage);
  const modes = automationModes({ canManage, atApproval, workflows: workflows.length, current: value.mode });
  const chosen = new Set(value.workflow_ids ?? []);
  const hint = !atApproval && canManage ? `${WHY} Letting every automation react is chosen when approving.` : WHY;
  const toggle = (id: string, on: boolean) => {
    const next = new Set(chosen);
    if (on) next.add(id);
    else next.delete(id);
    onChange({ mode: "allow_selected", workflow_ids: [...next] });
  };
  return (
    <div className="grid gap-3">
      <FormField label="Automations while importing" hint={hint}>
        {(control) => (
          <SelectField
            {...control}
            value={value.mode}
            onValueChange={(mode) => onChange(mode === "allow_selected" ? { mode, workflow_ids: value.workflow_ids ?? [] } : { mode })}
            options={modes.map((mode) => ({ value: mode, label: AUTOMATION_LABELS[mode] }))}
          />
        )}
      </FormField>
      {value.mode === "allow_selected" && (
        <fieldset className="grid gap-2" data-testid="automation-workflows">
          <legend className="mb-1 text-sm font-medium">Workflows that may react</legend>
          {flow && list.isPending ? (
            <ListSkeleton rows={2} />
          ) : workflows.length === 0 ? (
            <p className="text-sm text-muted-foreground">You have no workflows to choose. Hold the automations back instead.</p>
          ) : (
            workflows.map((w) => (
              <label key={w.id} className="flex min-h-6 items-center gap-2 text-sm">
                <Checkbox checked={chosen.has(w.id)} onCheckedChange={(v) => toggle(w.id, v === true)} />
                {w.name}
              </label>
            ))
          )}
          {workflows.length > 0 && chosen.size === 0 && <p className="text-sm text-muted-foreground">Choose at least one workflow.</p>}
        </fieldset>
      )}
    </div>
  );
}
