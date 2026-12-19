"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { defaultHint, draftToOptions, optionsToDraft, RETRY_MAX_ATTEMPTS, RETRY_MAX_BACKOFF_S, validateOptionsDraft, type OptionsDraft } from "@/lib/flow/flow-options";
import type { FlowSettings, FlowWorkflow } from "@/lib/flow/types";
import { hasErrors, type FieldErrors } from "@/lib/utils/validation";
import { useFlowSettings } from "./flow-status";

/** NumberInput gives NaN for an empty field; optional fields read that as "use the server default". */
const orDefault = (value: number) => (Number.isNaN(value) ? null : value);

function ceiling(value: number | undefined, unit: string): string {
  return value === undefined ? "" : ` The server allows at most ${value.toLocaleString("en-US")}${unit ? ` ${unit}` : ""}.`;
}

function OptionsForm({ workflow, settings, onClose }: { workflow: FlowWorkflow; settings: FlowSettings | undefined; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<OptionsDraft>(() => optionsToDraft(workflow.options));
  const [errors, setErrors] = useState<FieldErrors>({});
  const set = (patch: Partial<OptionsDraft>) => setDraft((d) => ({ ...d, ...patch }));
  const save = useMutation({
    mutationFn: () => flowApi.update(workflow.id, { options: draftToOptions(draft) }),
    onSuccess: (saved) => {
      queryClient.setQueryData(flowKeys.workflow(workflow.id), saved);
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
      toast.success(`Settings of “${workflow.name}” saved`);
      onClose();
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length > 0) {
        // Server paths look like options.max_actions or options.retry.attempts.
        const mapped: FieldErrors = {};
        for (const [key, message] of Object.entries(error.fieldErrors)) mapped[key.replace(/^options\./, "").replace("retry.", "retry_")] = message;
        setErrors(mapped);
      }
      toast.error(errorMessage(error, "Couldn’t save the settings."));
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const found = validateOptionsDraft(draft, settings);
    setErrors(found);
    if (hasErrors(found)) return;
    save.mutate();
  };
  const chainDefault = settings ? (settings.chain_events ? "allow" : "don’t allow") : null;
  return (
    <form noValidate onSubmit={submit} className="grid gap-5" data-testid="flow-options-form">
      <fieldset className="grid gap-3">
        <legend className="mb-1 text-sm font-semibold">How often it may run</legend>
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Cooldown" error={errors.cooldown_s} hint="Time to wait after a run before it can start again. 0 = no cooldown.">
            {(c) => <NumberInput {...c} value={draft.cooldown_s} onValueChange={(v) => set({ cooldown_s: v })} suffix="seconds" />}
          </FormField>
          <FormField label="Runs per hour" optional error={errors.max_runs_per_hour} hint={`${defaultHint(settings?.max_runs_per_hour)} Starts over the limit are skipped.`}>
            {(c) => <NumberInput {...c} value={draft.max_runs_per_hour} onValueChange={(v) => set({ max_runs_per_hour: orDefault(v) })} placeholder={settings ? String(settings.max_runs_per_hour) : "Default"} />}
          </FormField>
          <FormField label="At the same time" error={errors.concurrency} hint={`Executions of this workflow at once; more wait as pending.${ceiling(settings?.max_concurrent, "")}`}>
            {(c) => <NumberInput {...c} value={draft.concurrency} onValueChange={(v) => set({ concurrency: v })} />}
          </FormField>
        </div>
      </fieldset>

      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-semibold">Events caused by workflows</legend>
        <FormField
          label="Can events caused by a workflow start this one?"
          hint={
            <>
              When a workflow does something (adds a track to a playlist, finishes a download), that causes an event too. Usually only things people and
              Sonara do start this workflow.{chainDefault ? ` The server default is: ${chainDefault}.` : ""}
            </>
          }
        >
          {(c) => (
            <SelectField
              {...c}
              className="max-w-xs"
              value={draft.chain_events}
              onValueChange={(chain_events) => set({ chain_events })}
              options={[
                { value: "default", label: chainDefault ? `Server default (${chainDefault})` : "Server default" },
                { value: "block", label: "No, only people and Sonara" },
                { value: "allow", label: "Yes, workflows too" },
              ]}
            />
          )}
        </FormField>
        {(draft.chain_events === "allow" || (draft.chain_events === "default" && settings?.chain_events)) && (
          <p role="note" className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 p-2.5 text-xs text-pretty" data-testid="flow-chain-warning">
            <TriangleAlert className="mt-px size-3.5 shrink-0" aria-hidden />
            <span>
              Workflows can then start each other, and could keep doing so. Sonara stops a chain after{" "}
              {settings ? `${settings.max_depth} ${settings.max_depth === 1 ? "hop" : "hops"}` : "a few hops"}, and when a workflow would run again in its own chain; those
              starts are recorded as skipped and the workflow shows a warning.
            </span>
          </p>
        )}
      </fieldset>

      <fieldset className="grid gap-3">
        <legend className="mb-1 text-sm font-semibold">Limits per execution</legend>
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Time limit" optional error={errors.timeout_minutes} hint={`${defaultHint(settings?.max_minutes, "minutes")} Waits and approvals don’t count.`}>
            {(c) => <NumberInput {...c} value={draft.timeout_minutes} onValueChange={(v) => set({ timeout_minutes: orDefault(v) })} suffix="minutes" placeholder={settings ? String(settings.max_minutes) : "Default"} />}
          </FormField>
          <FormField label="Action steps" optional error={errors.max_actions} hint={defaultHint(settings?.max_actions)}>
            {(c) => <NumberInput {...c} value={draft.max_actions} onValueChange={(v) => set({ max_actions: orDefault(v) })} placeholder={settings ? String(settings.max_actions) : "Default"} />}
          </FormField>
          <FormField
            label="Acquisitions per day"
            optional
            error={errors.daily_acquisitions}
            hint={`${defaultHint(settings?.daily_acquisitions)} Download quotas and acquisition rules still apply.`}
          >
            {(c) => (
              <NumberInput {...c} value={draft.daily_acquisitions} onValueChange={(v) => set({ daily_acquisitions: orDefault(v) })} placeholder={settings ? String(settings.daily_acquisitions) : "Default"} />
            )}
          </FormField>
          <FormField label="From Insights per day" optional error={errors.daily_insights} hint={`${defaultHint(settings?.daily_insights)} Counts reports, files, playlists and cards.`}>
            {(c) => <NumberInput {...c} value={draft.daily_insights} onValueChange={(v) => set({ daily_insights: orDefault(v) })} placeholder={settings ? String(settings.daily_insights) : "Default"} />}
          </FormField>
        </div>
      </fieldset>

      <fieldset className="grid gap-3">
        <legend className="mb-1 text-sm font-semibold">When an action fails</legend>
        <p className="-mt-1 text-xs text-muted-foreground">The default for every action; a step can set its own in the editor. Each retry waits twice as long as the one before, up to an hour.</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Retries" error={errors.retry_attempts} hint={`0 to ${RETRY_MAX_ATTEMPTS}.`}>
            {(c) => <NumberInput {...c} value={draft.retry_attempts} onValueChange={(v) => set({ retry_attempts: v })} />}
          </FormField>
          <FormField label="First wait" error={errors.retry_backoff_s} hint={`Up to ${RETRY_MAX_BACKOFF_S.toLocaleString("en-US")} seconds.`}>
            {(c) => <NumberInput {...c} value={draft.retry_backoff_s} onValueChange={(v) => set({ retry_backoff_s: v })} suffix="seconds" />}
          </FormField>
        </div>
        <FormField
          label="After the last retry"
          hint="Only for actions whose “Failed” output isn’t connected; a connected one always takes that path and the run ends partly completed."
        >
          {(c) => (
            <SelectField
              {...c}
              className="max-w-sm"
              value={draft.on_failure}
              onValueChange={(on_failure) => set({ on_failure })}
              options={[
                { value: "stop", label: "Stop the whole run (failed)" },
                { value: "continue", label: "Let other branches finish (partly completed)" },
              ]}
            />
          )}
        </FormField>
      </fieldset>
      {!settings && <p className="text-xs text-muted-foreground">Administrators set the server-wide defaults and limits; values above them are refused when you save.</p>}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** A workflow's own limits (`options`), next to the server-wide defaults when you may read them. */
export function FlowOptionsDialog({ workflow, onClose }: { workflow: { id: UUID; name: string }; onClose: () => void }) {
  const detail = useQuery({ queryKey: flowKeys.workflow(workflow.id), queryFn: () => flowApi.get(workflow.id) });
  const settings = useFlowSettings();
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl" data-testid="flow-options-dialog">
        <DialogHeader>
          <DialogTitle>Settings of “{workflow.name}”</DialogTitle>
          <DialogDescription>Limits that keep this workflow in check. Empty fields use the server-wide defaults.</DialogDescription>
        </DialogHeader>
        {detail.isPending ? (
          <Skeleton className="h-64" />
        ) : detail.isError ? (
          <ErrorState error={detail.error} title="Couldn’t load the workflow" onRetry={() => void detail.refetch()} />
        ) : (
          <OptionsForm key={detail.data.id} workflow={detail.data} settings={settings.data} onClose={onClose} />
        )}
      </DialogContent>
    </Dialog>
  );
}
