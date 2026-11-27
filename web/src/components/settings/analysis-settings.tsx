"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Play, XCircle } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { metadataApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { AnalysisSettings } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { notIncludedLabel } from "@/lib/metadata/analysis";
import type { FieldErrors } from "@/lib/utils/validation";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

function validate(value: AnalysisSettings): FieldErrors {
  const m = value.max_minutes;
  return Number.isInteger(m) && m >= 1 && m <= 60 ? {} : { max_minutes: "Use 1–60 minutes." };
}

function Availability({ ok, label, missing }: { ok: boolean; label: string; missing: string }) {
  return (
    <div className="flex items-start gap-2 text-sm" data-testid={`tool-${label.toLowerCase().split(" ")[0]}`}>
      {ok ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden /> : <XCircle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />}
      <span>
        <span className="font-medium">{label}</span>: {ok ? "available" : missing}
      </span>
    </div>
  );
}

function Counts({ items }: { items: [string, number][] }) {
  return (
    <dl className="grid grid-cols-3 gap-px overflow-hidden rounded-xl border bg-border">
      {items.map(([label, n]) => (
        <div key={label} className="grid gap-0.5 bg-card px-3 py-2">
          <dt className="text-xs text-muted-foreground">{label}</dt>
          <dd className="font-mono text-sm tabular-nums">{n.toLocaleString()}</dd>
        </div>
      ))}
    </dl>
  );
}

function StatusCard() {
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: queryKeys.analysisOverview, queryFn: metadataApi.analysisOverview, refetchInterval: 30_000 });
  const run = useMutation({
    mutationFn: metadataApi.runAnalysis,
    onSuccess: () => {
      toast.success("Analysis run started. It works through the library a file at a time.");
      window.setTimeout(() => void queryClient.invalidateQueries({ queryKey: queryKeys.analysisOverview }), 4000);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start an analysis run.")),
  });
  return (
    <SettingsSection title="Status" description="Analysis runs on the server every 15 minutes, one file at a time at low CPU priority.">
      {status.isPending ? (
        <Skeleton className="h-40" />
      ) : status.isError ? (
        <ErrorState error={status.error} title="Couldn’t load the analysis status" onRetry={() => void status.refetch()} />
      ) : (
        <div className="grid min-w-0 gap-4" data-testid="analysis-status">
          <div className="grid gap-2">
            <Availability ok={status.data.ffmpeg_available} label="FFmpeg" missing="not installed, so audio can’t be decoded or analyzed" />
            {status.data.fpcalc_available !== undefined && (
              <Availability ok={status.data.fpcalc_available} label="Chromaprint (fpcalc)" missing="not installed, so duplicates can’t be found by sound (ISRC and MusicBrainz duplicates still are)" />
            )}
            {status.data.problem && status.data.ffmpeg_available && status.data.fpcalc_available !== false && <p className="text-sm text-destructive">{status.data.problem}</p>}
            {(!status.data.ffmpeg_available || status.data.fpcalc_available === false) && (
              <p className="text-xs text-muted-foreground">The Docker image includes both. A manual install needs ffmpeg and fpcalc on the worker’s PATH.</p>
            )}
          </div>
          <div className="grid gap-1.5">
            <h3 className="text-sm font-medium">Tracks analyzed</h3>
            <Counts
              items={[
                ["Analyzed", status.data.counts.analyzed],
                ["Waiting", status.data.counts.pending],
                ["Failed", status.data.counts.failed],
              ]}
            />
          </div>
          {status.data.fingerprints && (
            <div className="grid gap-1.5">
              <h3 className="text-sm font-medium">Fingerprints for duplicate detection</h3>
              <Counts
                items={[
                  ["Fingerprinted", status.data.fingerprints.fingerprinted],
                  ["Waiting", status.data.fingerprints.pending],
                  ["Failed", status.data.fingerprints.failed],
                ]}
              />
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            Analyzer version {status.data.analyzer_version} · up to {status.data.max_minutes} minute{status.data.max_minutes === 1 ? "" : "s"} of each file.{" "}
            {!status.data.enabled && "Analysis is turned off below."}
          </p>
          {status.data.not_included.length > 0 && (
            <p className="text-xs text-muted-foreground">
              Not available in this build: {status.data.not_included.map(notIncludedLabel).join(", ")}. They need machine-learning models Sonara doesn’t ship.
            </p>
          )}
          <div>
            <Button type="button" variant="outline" onClick={() => run.mutate()} disabled={run.isPending || !status.data.enabled}>
              <Play aria-hidden /> {run.isPending ? "Starting…" : "Run now"}
            </Button>
          </div>
        </div>
      )}
    </SettingsSection>
  );
}

function SettingsCard() {
  const settings = useSettingsGroup("analysis", validate);
  const queryClient = useQueryClient();
  return (
    <form
      noValidate
      onSubmit={async (e) => {
        e.preventDefault();
        if (await settings.save()) void queryClient.invalidateQueries({ queryKey: queryKeys.analysisOverview });
      }}
    >
      <SettingsSection
        title="Settings"
        description="Analysis is local: FFmpeg decodes each file and Sonara measures it. Nothing is uploaded."
        footer={
          settings.value && (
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
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-32" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load analysis settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          settings.value && (
            <div className="grid gap-2">
              <SwitchRow
                className="pt-0"
                title="Analyze audio"
                description="Measure loudness, tempo, key and silence, estimate energy and danceability, and compute fingerprints for duplicate detection."
                control={(p) => <Switch {...p} checked={settings.value!.enabled} onCheckedChange={(enabled) => settings.setDraft((c) => ({ ...c, enabled }))} />}
              />
              <FormField label="Analyze at most" error={settings.errors.max_minutes} hint="Of each file, from the start (1–60 minutes). Shorter is faster on long mixes.">
                {(control) => (
                  <NumberInput
                    {...control}
                    className="max-w-40"
                    value={settings.value!.max_minutes}
                    onValueChange={(v) => settings.setDraft((c) => ({ ...c, max_minutes: v }))}
                    suffix="minutes"
                  />
                )}
              </FormField>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

export function AnalysisSettingsPage() {
  const user = useCurrentUser();
  const canEditServer = hasPermission(user, "system.manage");
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Audio analysis" description="Optional, local and CPU-only. Results appear in each track’s Audio analysis and feed mood and activity suggestions." />
      <StatusCard />
      <SettingsCard />
      <SettingsSection title="Moods from analysis" description="Inferring moods and activities from analysis and rules is a separate switch.">
        <p className="text-sm text-muted-foreground text-pretty">
          The <span className="font-medium text-foreground">Automatic categorisation</span> setting under Server settings → Background turns analysis- and rule-based moods
          on or off. Moods from your files’ tags always apply. Uncertain ones wait on the{" "}
          <Link href="/review" className="font-medium text-foreground underline-offset-4 hover:underline">
            review page
          </Link>
          .
        </p>
        {canEditServer ? (
          <div>
            <Button asChild variant="outline" size="sm">
              <Link href="/settings/server?tab=background">Open Background settings</Link>
            </Button>
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">Only administrators can change server settings.</p>
        )}
      </SettingsSection>
    </div>
  );
}
