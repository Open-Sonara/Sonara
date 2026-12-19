"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { OctagonX, Play } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { settingsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { validateFlowSettings } from "@/lib/flow/flow-options";
import type { FlowSettings } from "@/lib/flow/types";
import { cn } from "@/lib/utils";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

type Settings = ReturnType<typeof useSettingsGroup<"flow">>;

/** The emergency stop: saved at once (not with the form), after a confirmation. */
function EmergencyStop({ settings }: { settings: Settings }) {
  const queryClient = useQueryClient();
  const saved = settings.query.data;
  const [confirming, setConfirming] = useState(false);
  const stopped = Boolean(saved?.suspended);
  // The form below is being edited (its value is a draft, not the saved settings).
  const editing = settings.value !== saved;
  const toggle = useMutation({
    mutationFn: (suspended: boolean) => settingsApi.put("flow", { ...(saved as FlowSettings), suspended }),
    onSuccess: (next) => {
      queryClient.setQueryData(queryKeys.settingsGroup("flow"), next);
      // Unsaved edits below take the new stop state, so saving them later doesn't undo it.
      if (editing) settings.setDraft((c) => ({ ...c, suspended: next.suspended }));
      toast.success(next.suspended ? "Flow is stopped for the whole server" : "Flow is running again");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change the emergency stop.")),
  });
  if (!saved) return null;
  return (
    <section
      aria-labelledby="flow-stop-title"
      className={cn("grid gap-3 rounded-2xl border p-5 md:p-6", stopped ? "border-destructive/50 bg-destructive/10" : "border-destructive/30 bg-card")}
      data-testid="flow-emergency-stop"
      data-stopped={stopped ? "true" : "false"}
    >
      <div className="flex flex-wrap items-start gap-3">
        <OctagonX className="mt-0.5 size-5 shrink-0 text-destructive" aria-hidden />
        <div className="grid min-w-0 flex-1 gap-1">
          <h2 id="flow-stop-title" className="text-base font-semibold tracking-tight">
            {stopped ? "Flow is stopped (emergency stop)" : "Emergency stop"}
          </h2>
          <p className="text-sm text-muted-foreground text-pretty">
            {stopped
              ? "No workflow starts on this server, by trigger or by hand, and everyone using Flow sees an alert. Resume when the problem is fixed."
              : "Stops every workflow on the server at once, for everyone. Workflows that are running finish the step they’re on, then stop and are marked cancelled (reason: suspended). No triggers fire and no new runs start until you resume."}
          </p>
        </div>
        <Button variant={stopped ? "default" : "destructive"} onClick={() => setConfirming(true)} disabled={toggle.isPending} data-testid="flow-stop-toggle">
          {stopped ? <Play aria-hidden /> : <OctagonX aria-hidden />} {stopped ? "Resume Flow" : "Stop all workflows"}
        </Button>
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={stopped ? "Resume Flow?" : "Stop all workflows?"}
        description={
          stopped
            ? "Triggers fire again and enabled workflows start as before. Executions cancelled by the stop don’t come back; retry them from their history if needed."
            : "Every running workflow finishes its current step, then stops as cancelled. Nothing starts again until you resume here. This affects every person’s workflows and the system’s."
        }
        confirmLabel={stopped ? "Resume Flow" : "Stop all workflows"}
        destructive={!stopped}
        onConfirm={() => toggle.mutateAsync(!stopped)}
      />
    </section>
  );
}

function Limit({
  label,
  hint,
  value,
  onChange,
  error,
  suffix,
}: {
  label: string;
  hint: string;
  value: number;
  onChange: (value: number) => void;
  error?: string;
  suffix?: string;
}) {
  return (
    <FormField label={label} hint={hint} error={error}>
      {(c) => <NumberInput {...c} className="max-w-48" value={value} onValueChange={onChange} suffix={suffix} />}
    </FormField>
  );
}

/** Settings → Flow: the switch for the whole server, the emergency stop, and the limits every workflow runs within. */
export function FlowSettingsPage() {
  const settings = useSettingsGroup("flow", validateFlowSettings);
  const v = settings.value;
  const e = settings.errors;
  const set = (patch: Partial<FlowSettings>) => settings.setDraft((c) => ({ ...c, ...patch }));
  return (
    <div className="grid min-w-0 gap-6" data-testid="flow-settings">
      <PageIntro
        title="Flow"
        description={
          <>
            Limits for Sonara Flow, the workflows people build on the <Link href="/flow" className="underline underline-offset-4">Flow page</Link>. Workflows can lower or raise
            their own limits within these.
          </>
        }
      />
      {settings.query.isPending ? (
        <Skeleton className="h-72 rounded-2xl" />
      ) : settings.query.isError ? (
        <ErrorState error={settings.query.error} title="Couldn’t load the Flow settings" onRetry={() => void settings.query.refetch()} />
      ) : (
        v && (
          <>
            <EmergencyStop settings={settings} />
            <form
              noValidate
              onSubmit={(event) => {
                event.preventDefault();
                void settings.save();
              }}
              className="grid gap-6"
            >
              <SettingsSection
                title="Workflows on this server"
                footer={
                  <>
                    {settings.dirty && (
                      <Button type="button" variant="ghost" onClick={settings.reset}>
                        Discard changes
                      </Button>
                    )}
                    <Button type="submit" disabled={!settings.dirty || settings.saving}>
                      {settings.saving ? "Saving…" : "Save changes"}
                    </Button>
                  </>
                }
              >
                <div className="grid gap-1">
                  <SwitchRow
                    className="pt-0"
                    title="Flow"
                    description="Off: no triggers fire and no runs start, by trigger or by hand. Workflows can still be built and edited, and steps already waiting stay where they are."
                    control={(c) => <Switch {...c} checked={v.enabled} onCheckedChange={(enabled) => set({ enabled })} data-testid="flow-enabled" />}
                  />
                  <SwitchRow
                    title="Events caused by workflows start workflows"
                    description="The default for new workflows; each can change it. When on, a workflow’s actions (adding a track, finishing a download) can start other workflows, up to the depth below."
                    control={(c) => <Switch {...c} checked={v.chain_events} onCheckedChange={(chain_events) => set({ chain_events })} />}
                  />
                </div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <Limit label="Running at once" hint="Executions running at the same time across the server. More wait as pending." value={v.max_concurrent} onChange={(x) => set({ max_concurrent: x })} error={e.max_concurrent} />
                  <Limit
                    label="Chain depth"
                    hint="How many times in a row a workflow’s action may start another workflow. Starts beyond it are skipped and recorded."
                    value={v.max_depth}
                    onChange={(x) => set({ max_depth: x })}
                    error={e.max_depth}
                    suffix="hops"
                  />
                </div>
              </SettingsSection>

              <SettingsSection title="Limits per execution" description="An execution that goes past one fails (or times out) with the limit it reached in its history.">
                <div className="grid gap-4 sm:grid-cols-2">
                  <Limit label="Action steps" hint="Action steps one execution may run." value={v.max_actions} onChange={(x) => set({ max_actions: x })} error={e.max_actions} />
                  <Limit
                    label="Running time"
                    hint="Not counting waits and approvals. Longer executions end as timed out."
                    value={v.max_minutes}
                    onChange={(x) => set({ max_minutes: x })}
                    error={e.max_minutes}
                    suffix="minutes"
                  />
                  <Limit label="For Each items" hint="Items one For Each step may go through." value={v.max_loop_items} onChange={(x) => set({ max_loop_items: x })} error={e.max_loop_items} />
                </div>
              </SettingsSection>

              <SettingsSection title="Defaults per workflow" description="What each workflow gets unless its own settings say otherwise.">
                <div className="grid gap-4 sm:grid-cols-2">
                  <Limit
                    label="Runs per hour"
                    hint="Starts over the limit are skipped. A workflow that hits it three hours running is suspended and its owner told."
                    value={v.max_runs_per_hour}
                    onChange={(x) => set({ max_runs_per_hour: x })}
                    error={e.max_runs_per_hour}
                  />
                  <Limit
                    label="Acquisitions per day"
                    hint="Download actions a workflow may take each day. Acquisition rules, approvals and quotas still apply on top."
                    value={v.daily_acquisitions}
                    onChange={(x) => set({ daily_acquisitions: x })}
                    error={e.daily_acquisitions}
                  />
                  <Limit
                    label="From Insights per day"
                    hint="Reports, files, playlists and cards a workflow may make from Insights each day."
                    value={v.daily_insights}
                    onChange={(x) => set({ daily_insights: x })}
                    error={e.daily_insights}
                  />
                </div>
              </SettingsSection>

              <SettingsSection title="History">
                <Limit
                  label="Keep run history for"
                  hint="Finished executions older than this are deleted. Failed ones are kept twice as long."
                  value={v.history_days}
                  onChange={(x) => set({ history_days: x })}
                  error={e.history_days}
                  suffix="days"
                />
              </SettingsSection>
            </form>
          </>
        )
      )}
    </div>
  );
}
