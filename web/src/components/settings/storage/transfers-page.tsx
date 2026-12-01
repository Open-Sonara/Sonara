"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { TRANSFER_KINDS, limitsOf, limitsSummary, pauseBody, validateBackgroundSettings, withLimits, type PauseUntil } from "@/lib/storage/transfers";
import type { BackgroundStatus, TransferKind } from "@/lib/storage/types";
import { formatDateTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "../settings-section";
import { useSettingsGroup } from "../use-settings-group";
import { Fact, StorageNotice } from "./storage-parts";

const optional = (v: number) => (Number.isNaN(v) ? null : v);

function useStatus() {
  return useQuery({ queryKey: storageKeys.background, queryFn: storageApi.background, refetchInterval: 30_000 });
}

function kindLabel(kind: TransferKind | "all"): string {
  return kind === "all" ? "All background transfers" : (TRANSFER_KINDS.find((k) => k.kind === kind)?.label ?? kind);
}

function StatusSection() {
  const status = useStatus();
  const queryClient = useQueryClient();
  const refresh = () => void queryClient.invalidateQueries({ queryKey: storageKeys.background });
  const resume = useMutation({
    mutationFn: (kind: TransferKind | "all") => storageApi.resumeBackground({ kinds: kind === "all" ? null : [kind] }),
    onSuccess: (r) => {
      toast.success(r.resumed > 0 ? `Resumed. ${r.resumed} waiting ${r.resumed === 1 ? "job continues" : "jobs continue"}.` : "Resumed.");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t resume background transfers.")),
  });
  const s = status.data;
  return (
    <SettingsSection id="transfers-status" title="Now" description="What background work may run at the moment. Playback is never held back.">
      {status.isPending ? (
        <Skeleton className="h-28" />
      ) : status.isError ? (
        <ErrorState error={status.error} title="Couldn’t load the background transfers" onRetry={() => void status.refetch()} />
      ) : (
        s && (
          <div className="grid gap-4" data-testid="transfers-status">
            {!s.enabled && s.pauses.length === 0 && (
              <StorageNotice tone="info">The background transfer manager is off: background work runs as soon as it can, with each location’s own limits. Turn it on below to set limits per kind.</StorageNotice>
            )}
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              <Fact label="Remote streams now">{s.remote_streams === null ? "Not tracked on this server" : s.remote_streams.toLocaleString("en-US")}</Fact>
              <Fact label="Jobs waiting">{s.waiting_jobs.toLocaleString("en-US")}</Fact>
              <Fact label="Next billing period">{formatDateTime(s.next_billing_period)}</Fact>
            </dl>
            {s.pauses.length > 0 && (
              <ul className="grid gap-2" aria-label="Pauses">
                {s.pauses.map((p) => (
                  <li key={p.kind} className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-sm">
                    <span className="min-w-0">
                      <span className="font-medium">{kindLabel(p.kind)}</span> paused {p.until ? `until ${formatDateTime(p.until)}` : "until resumed"}
                      {p.reason ? <span className="text-muted-foreground"> · {p.reason}</span> : null}
                    </span>
                    <Button size="sm" variant="outline" onClick={() => resume.mutate(p.kind)} disabled={resume.isPending}>
                      <Play aria-hidden /> Resume
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            <ul className="grid gap-1.5" aria-label="Kinds of background work">
              {s.kinds.map((k) => (
                <li key={k.kind} className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
                  <ToneBadge tone={k.blocked ? "warning" : "good"}>{k.blocked ? "Waiting" : "May run"}</ToneBadge>
                  <span className="font-medium">{k.label}</span>
                  <span className="min-w-0 text-muted-foreground">{k.blocked ? k.blocked.replace(/^Waiting: /, "") : limitsSummary(k.limits, k.options)}</span>
                </li>
              ))}
            </ul>
            <PauseForm status={s} onDone={refresh} />
          </div>
        )
      )}
    </SettingsSection>
  );
}

function PauseForm({ status, onDone }: { status: BackgroundStatus; onDone: () => void }) {
  const [kinds, setKinds] = useState<TransferKind[]>([]);
  const [until, setUntil] = useState<PauseUntil>("resumed");
  const [hours, setHours] = useState(6);
  const [reason, setReason] = useState("");
  const pause = useMutation({
    mutationFn: () => storageApi.pauseBackground(pauseBody(kinds, until, hours, reason)),
    onSuccess: () => {
      toast.success("Paused. Running jobs stop after the file in progress.");
      setKinds([]);
      setReason("");
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t pause background transfers.")),
  });
  return (
    <details className="rounded-lg border px-3 py-2">
      <summary className="cursor-pointer text-sm font-medium">Pause background transfers</summary>
      <form
        noValidate
        className="grid gap-4 pt-3"
        onSubmit={(e) => {
          e.preventDefault();
          pause.mutate();
        }}
      >
        <fieldset className="grid gap-1.5">
          <legend className="pb-1 text-sm font-medium">Kinds</legend>
          <p className="text-[0.8rem] text-muted-foreground">None chosen: every kind.</p>
          <div className="grid gap-1.5 sm:grid-cols-2">
            {status.kinds.map((k) => (
              <Label key={k.kind} className="flex items-center gap-2.5 rounded-lg border px-3 py-2 font-normal">
                <Checkbox checked={kinds.includes(k.kind)} onCheckedChange={(on) => setKinds((c) => (on === true ? [...c, k.kind] : c.filter((x) => x !== k.kind)))} />
                <span className="min-w-0 text-sm">{k.label}</span>
              </Label>
            ))}
          </div>
        </fieldset>
        <div className="grid gap-4 sm:grid-cols-3">
          <FormField label="Until">
            {(c) => (
              <SelectField<PauseUntil>
                {...c}
                value={until}
                onValueChange={setUntil}
                options={[
                  { value: "resumed", label: "Until resumed" },
                  { value: "hours", label: "For a number of hours" },
                  { value: "billing_period", label: "Until the next billing period" },
                ]}
              />
            )}
          </FormField>
          {until === "hours" && <FormField label="Hours">{(c) => <NumberInput {...c} value={hours} onValueChange={(n) => setHours(Number.isNaN(n) ? 1 : n)} suffix="hours" />}</FormField>}
          <FormField label="Reason" optional>
            {(c) => <Input {...c} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} />}
          </FormField>
        </div>
        <div>
          <Button type="submit" variant="outline" disabled={pause.isPending}>
            <Pause aria-hidden /> {pause.isPending ? "Pausing…" : "Pause"}
          </Button>
        </div>
      </form>
    </details>
  );
}

function SettingsForm() {
  const settings = useSettingsGroup("storage_background", validateBackgroundSettings);
  const status = useStatus();
  const queryClient = useQueryClient();
  const v = settings.value;
  const streamsTracked = status.data ? status.data.remote_streams !== null : true;
  const errorFor = (kind: TransferKind, key: string) => settings.errors[`kinds.${kind}.${key}`] ?? (key === "window" ? settings.errors[`kinds.${kind}`] : undefined);
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save().then((ok) => ok && void queryClient.invalidateQueries({ queryKey: storageKeys.background }));
      }}
    >
      <SettingsSection
        id="transfers-settings"
        title="Limits"
        description="Limits per kind of background work on remote storage. Interactive playback always comes first."
        footer={
          v && (
            <Button type="submit" disabled={!settings.dirty || settings.saving}>
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-64" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load the background transfer settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-5" data-testid="transfers-settings">
              <SwitchRow
                className="pt-0"
                title="Limit background transfers"
                description="Off: nothing below applies. On: bandwidth, jobs at once, transfer windows and pauses during remote streams apply, and each location’s rate and concurrency limits are kept strictly."
                control={(p) => <Switch {...p} checked={v.enabled} onCheckedChange={(on) => settings.setDraft((c) => ({ ...c, enabled: on }))} />}
              />
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField label="Time zone of the windows" error={settings.errors.timezone} hint="For example Europe/Berlin, America/New_York or UTC.">
                  {(c) => <Input {...c} value={v.timezone} onChange={(e) => settings.setDraft((cur) => ({ ...cur, timezone: e.target.value }))} maxLength={64} />}
                </FormField>
                <FormField label="All background work together" optional error={settings.errors.total_mbps} hint="Shared by every kind and every worker.">
                  {(c) => <NumberInput {...c} value={v.total_mbps} onValueChange={(n) => settings.setDraft((cur) => ({ ...cur, total_mbps: optional(n) }))} suffix="Mbps" />}
                </FormField>
              </div>
              <ul className="grid gap-3" aria-label="Kinds">
                {TRANSFER_KINDS.map(({ kind, label, description, options }) => {
                  const l = limitsOf(v, kind);
                  const set = (change: Parameters<typeof withLimits>[2]) => settings.setDraft((cur) => withLimits(cur, kind, change));
                  return (
                    <li key={kind} className="grid gap-3 rounded-xl border p-4" data-testid={`transfer-kind-${kind}`}>
                      <div className="grid gap-0.5">
                        <p className="text-sm font-medium">{label}</p>
                        <p className="text-[0.8rem] text-muted-foreground">{description}</p>
                      </div>
                      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                        <FormField label="Bandwidth" optional error={errorFor(kind, "mbps")}>
                          {(c) => <NumberInput {...c} value={l.mbps} onValueChange={(n) => set({ mbps: optional(n) })} suffix="Mbps" />}
                        </FormField>
                        {options.includes("max_jobs") && (
                          <FormField label="Jobs at once" optional error={errorFor(kind, "max_jobs")}>
                            {(c) => <NumberInput {...c} value={l.max_jobs} onValueChange={(n) => set({ max_jobs: optional(n) })} />}
                          </FormField>
                        )}
                        {options.includes("window") && (
                          <>
                            <FormField label="Runs from" optional error={errorFor(kind, "window")}>
                              {(c) => <Input {...c} type="time" value={l.window_start ?? ""} onChange={(e) => set({ window_start: e.target.value || null })} />}
                            </FormField>
                            <FormField label="Until" optional hint="Before the start: the next day.">
                              {(c) => <Input {...c} type="time" value={l.window_end ?? ""} onChange={(e) => set({ window_end: e.target.value || null })} />}
                            </FormField>
                          </>
                        )}
                      </div>
                      {options.includes("pause_streams") && (
                        <SwitchRow
                          className="py-0"
                          title="Wait while someone streams from outside the home network"
                          description={streamsTracked ? "Running jobs pause after the file in progress and continue when the streams stop." : "This server doesn’t track active remote streams, so this has no effect yet."}
                          control={(p) => <Switch {...p} checked={l.pause_during_remote_streams} onCheckedChange={(on) => set({ pause_during_remote_streams: on })} />}
                        />
                      )}
                    </li>
                  );
                })}
              </ul>
              <p className="text-xs text-muted-foreground">
                Jobs can also wait for the next billing period: choose it when you create a{" "}
                <Link href="/settings/storage/replications/new" className="underline underline-offset-4">
                  replication
                </Link>{" "}
                or{" "}
                <Link href="/settings/storage/migrations/new" className="underline underline-offset-4">
                  migration
                </Link>
                . Limits for a location’s requests per second and connections at once are in its settings.
              </p>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

/** Settings → Storage → Background transfers (Phase 34). */
export function TransfersPage() {
  return (
    <div className="grid min-w-0 gap-6" data-testid="transfers-page">
      <PageIntro
        title="Background transfers"
        description="Replication, migration, scans, analysis and cache warming move data to and from remote storage in the background. Limit how fast and when, so they don’t get in the way of playback or run up costs."
      />
      <StatusSection />
      <SettingsForm />
    </div>
  );
}
