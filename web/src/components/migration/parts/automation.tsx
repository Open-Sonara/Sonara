"use client";

/**
 * Sonara Migration (Phase 38), MC: the follow-up automation preview and approval (`/migration/jobs/{id}/followup`),
 * "Review imported monitoring" with usage estimates (`/migration/jobs/{id}/monitoring`), quality analysis of the
 * imported audio, the options of the collections, monitoring, quality profile and automation categories, and applying
 * a migration plan template to a draft (`/migration/plans/{id}/template`). Owned by MC.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, FileUp, Play, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { type ChangeEvent, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { registryApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { migrationKeys } from "@/lib/migration/api";
import {
  type ActivationKind,
  type ActivationResult,
  activationText,
  chosenEvents,
  defaultWorkflowIds,
  effectLabels,
  type FollowupSelection,
  followupResultText,
  hasFollowup,
  heldBackText,
  MONITORING_KIND_LABELS,
  migrationAutomationApi,
  migrationAutomationKeys,
  monitoringItemsText,
  monitoringReviewable,
  POLICY_LABELS,
  parsePlanPreset,
  parseTemplateRef,
  presetProblemLines,
  qualityAnalysisText,
  requestsText,
  waitingKinds,
} from "@/lib/migration/automation";
import type { MigrationCategory } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import type { CategoryOptionsPart, CategoryOptionsProps, JobPartProps, MigrationPart, PlanPartProps } from "./types";

// --- follow-up automation ------------------------------------------------------------------------------------------

function QualityAnalysis({ jobId }: { jobId: UUID }) {
  const run = useMutation({
    mutationFn: () => migrationAutomationApi.qualityAnalysis(jobId),
    onSuccess: (result) => toast.success(qualityAnalysisText(result)),
    onError: (error) =>
      toast.error(isApiError(error) && error.code === "ffmpeg_missing" ? "Quality analysis needs FFmpeg on the server." : errorMessage(error, "Couldn’t ask for the analysis.")),
  });
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3" data-testid="migration-quality-analysis">
      <p className="min-w-0 flex-1 text-[0.8rem] text-muted-foreground text-pretty">
        Sonara Quality can analyze the audio this migration brought in, in small batches through its own queue. Format labels from the old app are never taken as verified quality.
      </p>
      <Button variant="outline" size="sm" onClick={() => run.mutate()} disabled={run.isPending} data-testid="migration-quality-analysis-run">
        <AudioLines aria-hidden /> Analyze the imported audio
      </Button>
    </div>
  );
}

function FollowupPanel({ jobId }: { jobId: UUID }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const discardId = useId();
  const preview = useQuery({ queryKey: migrationAutomationKeys.followup(jobId), queryFn: () => migrationAutomationApi.followup(jobId), retry: false });
  const [chosen, setChosen] = useState<UUID[] | null>(null);
  const [discard, setDiscard] = useState(false);
  const approve = useMutation({
    mutationFn: (selection: FollowupSelection) => migrationAutomationApi.approveFollowup(jobId, selection),
    onSuccess: (result) => {
      toast.success(followupResultText(result));
      setChosen(null);
      setDiscard(false);
      void queryClient.invalidateQueries({ queryKey: migrationKeys.job(jobId) });
      void queryClient.invalidateQueries({ queryKey: migrationKeys.jobs });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t review the follow-up.")),
  });
  if (preview.isPending) return <ListSkeleton rows={2} />;
  if (preview.isError) return <ErrorState error={preview.error} title="Couldn’t load the follow-up" onRetry={() => void preview.refetch()} />;
  const data = preview.data;
  const selected = chosen ?? defaultWorkflowIds(data.workflows);
  const events = chosenEvents(data, selected);
  const pending = data.events.pending;
  const waiting = monitoringItemsText(data.monitoring);
  const toggle = (id: UUID, on: boolean) => setChosen(on ? [...new Set([...selected, id])] : selected.filter((w) => w !== id));
  return (
    <div className="grid min-w-0 gap-3" data-testid="migration-followup">
      <div className="grid gap-1">
        <p className="text-sm">
          <span className="font-medium">{POLICY_LABELS[data.policy] ?? "Automation"}</span>: {heldBackText(data)}
        </p>
        {data.reviewed_at ? (
          <p className="flex items-center gap-1.5 text-[0.8rem] text-muted-foreground" data-testid="migration-followup-reviewed">
            <ShieldCheck className="size-3.5" aria-hidden /> Reviewed {formatDateTime(data.reviewed_at)}. Favorites and follows this migration imported now count for automatic enrollment and acquisition.
          </p>
        ) : (
          <p className="text-[0.8rem] text-muted-foreground text-pretty" data-testid="migration-followup-gate">
            Until this is reviewed, the favorites, follows and listening this migration imported don’t start automatic monitoring, music video downloads or discovery acquisitions.
          </p>
        )}
      </div>
      {!data.finished ? (
        <p className="text-sm text-muted-foreground">You can review the follow-up once the migration has finished.</p>
      ) : (
        <>
          {data.event_types.length > 0 && (
            <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm" data-testid="migration-followup-events">
              {data.event_types.map((t) => (
                <li key={t.event_type}>
                  <span className="font-medium tabular-nums">{t.pending.toLocaleString("en-US")}</span> <span className="text-muted-foreground">{t.label.toLowerCase()}</span>
                  {t.people > 1 && <span className="text-muted-foreground"> ({t.people} people)</span>}
                </li>
              ))}
            </ul>
          )}
          {pending > 0 && data.workflows.length === 0 && <p className="text-sm text-muted-foreground">No enabled workflow listens to these events, so nothing would run.</p>}
          {pending > 0 && data.workflows.length > 0 && (
            <fieldset className="grid gap-2" data-testid="migration-followup-workflows">
              <legend className="mb-1 text-sm font-medium">Workflows that would run</legend>
              {data.workflows.map((w) => {
                const id = `followup-${jobId}-${w.id}`;
                return (
                  <div key={w.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 rounded-xl border px-3 py-2">
                    <Checkbox id={id} checked={selected.includes(w.id)} disabled={!w.can_approve || approve.isPending} onCheckedChange={(v) => toggle(w.id, v === true)} className="mt-0.5" />
                    <div className="grid min-w-0 flex-1 gap-1">
                      <Label htmlFor={id} className="font-medium">
                        {w.name}
                      </Label>
                      <span className="text-[0.8rem] text-muted-foreground">
                        {w.events.toLocaleString("en-US")} {w.events === 1 ? "event" : "events"}
                        {!w.can_approve && " · only an administrator can let this workflow run on imported data"}
                      </span>
                      {effectLabels(w).length > 0 && (
                        <span className="flex flex-wrap gap-1.5">
                          {effectLabels(w).map((e) => (
                            <ToneBadge key={e.label} tone={e.tone}>
                              {e.label}
                            </ToneBadge>
                          ))}
                        </span>
                      )}
                    </div>
                  </div>
                );
              })}
              <div className="flex items-center gap-2">
                <Checkbox id={discardId} checked={discard} disabled={approve.isPending} onCheckedChange={(v) => setDiscard(v === true)} />
                <Label htmlFor={discardId} className="text-sm font-normal">
                  Discard the events no chosen workflow receives
                </Label>
              </div>
            </fieldset>
          )}
          {waiting !== "nothing" && (
            <p className="text-[0.8rem] text-muted-foreground" data-testid="migration-followup-monitoring">
              Imported monitoring still waiting: {waiting}. It starts only when you start it under Imported monitoring.
            </p>
          )}
          {data.can_review && (pending > 0 || !data.reviewed_at) && (
            <div className="flex flex-wrap gap-2">
              {pending > 0 && events > 0 && (
                <Button size="sm" onClick={() => approve.mutate({ workflow_ids: selected, discard })} disabled={approve.isPending || selected.length === 0} data-testid="migration-followup-run">
                  <Play aria-hidden /> Run on {events.toLocaleString("en-US")} {events === 1 ? "event" : "events"}
                  {events > data.replay_limit && ` (${data.replay_limit.toLocaleString("en-US")} at a time)`}
                </Button>
              )}
              {!data.reviewed_at && (
                <Button size="sm" variant="outline" onClick={() => approve.mutate({ workflow_ids: [], discard })} disabled={approve.isPending} data-testid="migration-followup-skip">
                  Mark reviewed without running anything
                </Button>
              )}
            </div>
          )}
        </>
      )}
      {data.finished && hasPermission(user, "quality.use") && <QualityAnalysis jobId={jobId} />}
    </div>
  );
}

function FollowupPart({ job }: JobPartProps) {
  if (!hasFollowup(job)) return null;
  return <FollowupPanel jobId={job.id} />;
}

// --- imported monitoring --------------------------------------------------------------------------------------------

function MonitoringPanel({ jobId }: { jobId: UUID }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const preview = useQuery({ queryKey: migrationAutomationKeys.monitoring(jobId), queryFn: () => migrationAutomationApi.monitoring(jobId), retry: false });
  const [kinds, setKinds] = useState<ActivationKind[] | null>(null);
  const [last, setLast] = useState<ActivationResult | null>(null);
  const activate = useMutation({
    mutationFn: (chosen: ActivationKind[]) => migrationAutomationApi.activateMonitoring(jobId, chosen),
    onSuccess: (result) => {
      setLast(result);
      setKinds(null);
      toast.success(activationText(result));
      void queryClient.invalidateQueries({ queryKey: migrationKeys.job(jobId) });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the imported monitoring.")),
  });
  if (preview.isPending) return <ListSkeleton rows={2} />;
  if (preview.isError) return <ErrorState error={preview.error} title="Couldn’t load the imported monitoring" onRetry={() => void preview.refetch()} />;
  const data = preview.data;
  const waiting = waitingKinds(data.items);
  if (waiting.length === 0 && data.profiles.length === 0 && !last) return null;
  const selected = (kinds ?? waiting).filter((k) => waiting.includes(k));
  const over = data.limits.filter((l) => l.over_limit > 0);
  return (
    <div className="grid min-w-0 gap-3" data-testid="migration-monitoring">
      {waiting.length > 0 ? (
        <>
          <p className="text-sm" data-testid="migration-monitoring-items">
            Waiting paused: {monitoringItemsText(data.items, waiting)}. Nothing is checked or downloaded until you start it.
          </p>
          <p className="text-[0.8rem] text-muted-foreground text-pretty" data-testid="migration-monitoring-requests">
            {requestsText(data)}
          </p>
          {over.map((l) => (
            <p key={l.user_id} className="text-[0.8rem] text-pretty" data-testid="migration-monitoring-over">
              <ToneBadge tone="warning">Over a limit</ToneBadge> {l.user_id === user?.id ? "You have" : "One person has"} {l.waiting.toLocaleString("en-US")} waiting and room for {l.room.toLocaleString("en-US")} more monitored artists (limit {l.maximum.toLocaleString("en-US")}): the rest stay paused.
            </p>
          ))}
          <p className="text-[0.8rem] text-muted-foreground text-pretty">{data.acquisition.note}</p>
          <fieldset className="flex flex-wrap gap-x-4 gap-y-2" data-testid="migration-monitoring-kinds">
            <legend className="sr-only">What to start</legend>
            {waiting.map((k) => {
              const id = `monitoring-${jobId}-${k}`;
              return (
                <div key={k} className="flex items-center gap-2">
                  <Checkbox id={id} checked={selected.includes(k)} disabled={activate.isPending} onCheckedChange={(v) => setKinds(v === true ? [...selected, k] : selected.filter((s) => s !== k))} />
                  <Label htmlFor={id} className="text-sm font-normal">
                    {(data.items[k] ?? 0).toLocaleString("en-US")} {(data.items[k] ?? 0) === 1 ? MONITORING_KIND_LABELS[k].one : MONITORING_KIND_LABELS[k].many}
                  </Label>
                </div>
              );
            })}
          </fieldset>
          {!data.monitoring_enabled && data.unavailable_reason && <p className="text-sm text-muted-foreground">{data.unavailable_reason}</p>}
          <div>
            <Button size="sm" onClick={() => activate.mutate(selected)} disabled={!data.can_activate || selected.length === 0 || activate.isPending} data-testid="migration-monitoring-start">
              <Play aria-hidden /> {last && last.remaining > 0 ? "Start the next batch" : "Start monitoring"}
            </Button>
          </div>
        </>
      ) : (
        last && <p className="text-sm" data-testid="migration-monitoring-done">{activationText(last)}</p>
      )}
      {data.profiles.length > 0 && (
        <p className="text-[0.8rem] text-muted-foreground" data-testid="migration-monitoring-profiles">
          Suggested monitoring {data.profiles.length === 1 ? "profile" : "profiles"} to review: {data.profiles.map((p) => p.name).join(", ")}.{" "}
          <Link href="/collections/profiles" className="text-primary underline-offset-4 hover:underline">
            Open collection profiles
          </Link>
        </p>
      )}
    </div>
  );
}

function MonitoringReviewPart({ job }: JobPartProps) {
  if (!monitoringReviewable(job)) return null;
  return <MonitoringPanel jobId={job.id} />;
}

// --- category options ---------------------------------------------------------------------------------------------

const CATEGORY_NOTES: Partial<Record<MigrationCategory, string>> = {
  collections: "Collections arrive paused with monitoring and acquisition off, suggested monitoring profiles wait for review, and playlist subscriptions are created turned off, without syncing.",
  monitoring: "Monitored artists, releases and labels arrive paused with automatic acquisition off. Rows over your limits wait in the review queue. Start them after the migration under Imported monitoring.",
  quality_profiles: "Quality profiles arrive for review: upgrade monitoring off, improvements waiting for approval, replaced files kept as protected backups. Rules Sonara can’t express (VBR presets, format scores, “Unknown”) go to the review queue.",
  automation: "Workflows from a Sonara bundle arrive turned off and unpublished, without their secrets, for you to review.",
};

function MonitoringOptionsPart({ category, value, onChange, disabled }: CategoryOptionsProps) {
  const followId = useId();
  return (
    <div className="grid gap-3" data-testid={`migration-options-${category}`}>
      <p className="text-[0.8rem] text-muted-foreground text-pretty">{CATEGORY_NOTES[category]}</p>
      {category === "monitoring" && (
        <div className="flex items-start gap-3">
          <Switch id={followId} checked={value.follow_artists === true} disabled={disabled} onCheckedChange={(on) => onChange({ ...value, follow_artists: on })} />
          <div className="grid gap-0.5">
            <Label htmlFor={followId}>Follow every artist from the source</Label>
            <span className="text-[0.8rem] text-muted-foreground">Their new releases show up in your feeds. Monitoring still starts paused.</span>
          </div>
        </div>
      )}
    </div>
  );
}

// --- plan templates -----------------------------------------------------------------------------------------------

const NONE = "none";

function TemplatePart({ plan, disabled, onSaved }: PlanPartProps) {
  const queryClient = useQueryClient();
  const pickerId = useId();
  const fileRef = useRef<HTMLInputElement>(null);
  const [choice, setChoice] = useState<string>(NONE);
  const [problems, setProblems] = useState<string[]>([]);
  const editable = plan.state === "draft" && !disabled;
  const catalog = useQuery({ queryKey: [...migrationKeys.all, "registry-templates"], queryFn: () => registryApi.catalog(), retry: false, enabled: editable });
  const templates = (catalog.data?.templates ?? []).filter((t) => t.kind === "migration_plan" && t.compatible);
  const apply = useMutation({
    mutationFn: async (input: { content?: Record<string, unknown>; templateId?: string }) => {
      if (input.templateId) {
        const entry = templates.find((t) => t.id === input.templateId);
        const detail = await registryApi.template(input.templateId, entry?.latest_compatible ?? undefined);
        return migrationAutomationApi.applyTemplate(plan.id, detail.content, `${detail.id}@${detail.version}`);
      }
      return migrationAutomationApi.applyTemplate(plan.id, input.content ?? {});
    },
    onSuccess: (saved) => {
      setProblems([]);
      setChoice(NONE);
      toast.success("Applied the template. Check the plan’s categories and options, then preview it; nothing was imported.");
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plan(plan.id) });
      onSaved?.(saved);
    },
    onError: (error) => {
      setProblems(isApiError(error) ? presetProblemLines(error.fields) : []);
      toast.error(errorMessage(error, "Couldn’t apply the template."));
    },
  });
  const current = parseTemplateRef(plan.template_ref);
  const onFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    const parsed = parsePlanPreset(await file.text());
    if ("error" in parsed) {
      setProblems([parsed.error]);
      return;
    }
    apply.mutate({ content: parsed.preset as unknown as Record<string, unknown> });
  };
  if (!editable) {
    return current ? (
      <p className="text-sm text-muted-foreground" data-testid="migration-template-current">
        Started from the template {current.id}
        {current.version ? ` (version ${current.version})` : ""}.
      </p>
    ) : null;
  }
  return (
    <div className="grid min-w-0 gap-3" data-testid="migration-template">
      <p className="text-[0.8rem] text-muted-foreground text-pretty">
        A template fills in this draft’s categories, modes and policies. It never holds addresses, accounts or credentials, and it never lets automations run on imported data. Nothing is imported until you preview and approve the migration.
      </p>
      {current && (
        <p className="text-sm" data-testid="migration-template-current">
          Started from {current.id}
          {current.version ? ` (version ${current.version})` : ""}.
        </p>
      )}
      {templates.length > 0 && (
        <div className="flex flex-wrap items-end gap-2">
          <div className="grid min-w-56 flex-1 gap-1.5">
            <Label htmlFor={pickerId}>Registry template</Label>
            <Select value={choice} onValueChange={setChoice}>
              <SelectTrigger id={pickerId} className="w-full min-w-0" data-testid="migration-template-picker">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NONE}>Choose a template</SelectItem>
                {templates.map((t) => (
                  <SelectItem key={t.id} value={t.id}>
                    {t.name}
                    {t.official ? " (official)" : ""}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <Button size="sm" onClick={() => apply.mutate({ templateId: choice })} disabled={choice === NONE || apply.isPending} data-testid="migration-template-apply">
            Apply
          </Button>
        </div>
      )}
      <div>
        <input ref={fileRef} type="file" accept=".json,application/json" className="sr-only" tabIndex={-1} aria-hidden onChange={(e) => void onFile(e)} data-testid="migration-template-file" />
        <Button size="sm" variant="outline" onClick={() => fileRef.current?.click()} disabled={apply.isPending}>
          <FileUp aria-hidden /> Use a plan file
        </Button>
      </div>
      {problems.length > 0 && (
        <ul className="grid gap-0.5 text-[0.8rem] text-destructive" role="alert" data-testid="migration-template-problems">
          {problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --- the parts ------------------------------------------------------------------------------------------------------

/** Job page: automation held back during the migration, previewed and approved explicitly (approved imports and syncs). */
export const Followup: MigrationPart<JobPartProps> = { available: true, owner: "MC", heading: "Follow-up automation", appliesTo: ({ job }) => hasFollowup(job), Component: FollowupPart };

/** Job page: imported monitoring stays paused until reviewed, with request usage estimates (once the job stopped writing). */
export const MonitoringReview: MigrationPart<JobPartProps> = {
  available: true,
  owner: "MC",
  heading: "Imported monitoring",
  appliesTo: ({ job }) => monitoringReviewable(job),
  Component: MonitoringReviewPart,
};

/** Wizard steps `categories`/`matching`: collections, monitoring, quality profile and automation options. */
export const MonitoringOptions: CategoryOptionsPart = {
  available: true,
  owner: "MC",
  heading: "Monitoring and automation",
  categories: ["collections", "monitoring", "quality_profiles", "automation"],
  Component: MonitoringOptionsPart,
};

/** Plan page and wizard: start from a migration plan template. */
export const Template: MigrationPart<PlanPartProps> = { available: true, owner: "MC", heading: "Start from a template", Component: TemplatePart };
