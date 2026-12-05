"use client";

/**
 * Sonara Quality (Phase 36), QA: Audio Health (`/quality/health`): how intact the library is and how much of it is
 * analyzed, with files that couldn't be read kept apart from damaged ones, formats Sonara skipped, the scheduled
 * scans' settings and, for managers, a library verification.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { HeartPulse, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { analysisApi, analysisKeys, DECODE_LEVELS, FAILURE_LABELS, labelOf, LEVEL_HELP, LEVEL_LABELS, type Health, type RecentCheck } from "@/lib/quality/analysis";
import { qualityKeys } from "@/lib/quality/api";
import { visibleSections } from "@/lib/quality/nav";
import { INTEGRITY_LEVELS, type IntegrityLevel } from "@/lib/quality/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { CheckResultBadge, CountTile, FfmpegMissing, FileTitle, startErrorMessage, useCanManageQuality } from "./common";

export function HealthPage() {
  const canManage = useCanManageQuality();
  const [verifying, setVerifying] = useState(false);
  const health = useQuery({
    queryKey: analysisKeys.health,
    queryFn: analysisApi.health,
    refetchInterval: (q) => ((q.state.data?.active_jobs ?? 0) > 0 ? 10_000 : false),
  });

  return (
    <div className="grid min-w-0 gap-6" data-testid="audio-health">
      <PageIntro
        title="Audio health"
        description="Whether your audio files are intact and how much of the library is analyzed. A file whose storage didn’t answer is counted apart: that isn’t damage. Sonara never repairs, changes or deletes audio because of a check."
        actions={
          canManage && health.data ? (
            <Button onClick={() => setVerifying(true)}>
              <ShieldCheck aria-hidden /> Verify library
            </Button>
          ) : undefined
        }
      />
      {health.isPending ? (
        <Skeleton className="h-64" />
      ) : health.isError ? (
        <ErrorState error={health.error} title="Couldn’t load audio health" onRetry={() => void health.refetch()} />
      ) : (
        <HealthBody health={health.data} />
      )}
      {verifying && health.data && <VerifyLibraryDialog ffmpeg={health.data.ffmpeg} onClose={() => setVerifying(false)} />}
    </div>
  );
}

function HealthBody({ health }: { health: Health }) {
  const user = useCurrentUser();
  const settingsLinked = visibleSections(user).some((s) => s.key === "settings");
  const i = health.integrity;
  const a = health.analysis;
  const auth = health.authenticity;
  const suspected = (auth.possible_lossy_origin ?? 0) + (auth.likely_lossy_origin ?? 0);
  return (
    <>
      {!health.ffmpeg && <FfmpegMissing />}
      {health.files === 0 ? (
        <EmptyState icon={HeartPulse} title="No audio files yet" description="Audio health fills in once your libraries are scanned." />
      ) : (
        <>
          <SettingsSection title="Integrity" description={`${health.present.toLocaleString("en-US")} files present, ${health.missing.toLocaleString("en-US")} missing, ${health.unreadable.toLocaleString("en-US")} unreadable when last scanned.`}>
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6" data-testid="health-integrity">
              <CountTile label="Intact" value={i.ok} />
              <CountTile label="Warnings" value={i.warnings} tone="warning" />
              <CountTile label="Damaged" value={i.failed} tone="bad" href="/quality/corrupted" testId="health-damaged" />
              <CountTile label="Couldn’t be read" value={i.unavailable} testId="health-unavailable" />
              <CountTile label="Not verified" value={i.unknown} />
              <CountTile label="Diagnostic errors" value={health.diagnostic_errors} tone="warning" />
            </dl>
            <p className="text-xs text-muted-foreground">“Couldn’t be read” means the file’s storage didn’t answer (a disconnected drive or an offline storage service). Those files are checked again later and never counted as damaged.</p>
          </SettingsSection>

          <SettingsSection title="Analysis" description={`Measured loudness, peaks, spectrum and effective bit depth (analysis version ${health.algorithm_version}).`}>
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5" data-testid="health-analysis">
              <CountTile label="Analyzed" value={a.current} />
              <CountTile label="Older analysis" value={a.stale} href="/quality/analysis" />
              <CountTile label="Never analyzed" value={a.never} href="/quality/analysis" />
              <CountTile label="Couldn’t be read" value={a.deferred} href="/quality/analysis" />
              <CountTile label="Analysis failed" value={a.failed} tone="warning" href="/quality/analysis" />
            </dl>
          </SettingsSection>

          <SettingsSection title="Authenticity" description="Estimates from the spectrum, encoder tags and where a file came from. A cutoff alone never proves a lossy origin: mastering filters and older recordings can look the same.">
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5" data-testid="health-authenticity">
              <CountTile label="No suspicious indicators" value={auth.no_indicators} />
              <CountTile label="Possibly or likely transcoded" value={suspected} tone="warning" href="/quality/suspected-transcodes" testId="health-suspected" />
              <CountTile label="Upsampled or padded" value={auth.inflated_resolution} href="/quality/suspected-transcodes?kind=resolution" />
              <CountTile label="Confirmed genuine" value={auth.confirmed_by_source} />
              <CountTile label="Inconclusive" value={auth.not_assessable} />
            </dl>
          </SettingsSection>

          <RecentChecks title="Recent failures" description="The newest checks that found damage or problems." checks={health.recent_failures} empty="No check has failed recently." testId="health-recent-failures" />
          <RecentChecks
            title="Recently couldn’t be read"
            description="Checks that couldn’t read the file because its storage didn’t answer. Not damage."
            checks={health.recent_unavailable}
            empty="Every recent check could read its file."
            testId="health-recent-unavailable"
          />
        </>
      )}

      {health.skipped_formats.length > 0 && (
        <SettingsSection title="Formats Sonara can’t play" description="Audio files the latest scan of each library found but didn’t add, because Sonara can’t decode their format. Convert them to add them.">
          <ul className="grid gap-1.5" data-testid="health-skipped-formats">
            {health.skipped_formats.map((f) => (
              <li key={`${f.library_root_id}:${f.extension}`} className="flex min-w-0 flex-wrap items-baseline gap-x-2 rounded-lg border px-3 py-2 text-sm">
                <span className="font-mono">{f.extension}</span>
                <span className="text-muted-foreground">
                  {f.count.toLocaleString("en-US")} {f.count === 1 ? "file" : "files"} in {f.library_name}
                </span>
              </li>
            ))}
          </ul>
        </SettingsSection>
      )}

      <SettingsSection title="Scheduled checks" description="Scheduled analysis and verification run in the background, within their window and limits, and give way to playback. They’re off until an administrator turns them on.">
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2" data-testid="health-scans">
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">Scheduled analysis</dt>
            <dd className="font-medium">{health.scans.analysis_enabled ? "On" : "Off"}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">Scheduled verification</dt>
            <dd className="font-medium">{health.scans.verification_enabled ? "On" : "Off"}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">Window</dt>
            <dd className="font-medium">{health.scans.window_start && health.scans.window_end ? `${health.scans.window_start}–${health.scans.window_end} (${health.scans.timezone})` : "Any time"}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">Library verification depth</dt>
            <dd className="font-medium">{labelOf(LEVEL_LABELS, health.scans.library_scan_level)}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">Downloads are checked at</dt>
            <dd className="font-medium">{labelOf(LEVEL_LABELS, health.scans.acquisition_level)}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">Jobs running or queued</dt>
            <dd className="font-medium tabular-nums">{health.active_jobs.toLocaleString("en-US")}</dd>
          </div>
        </dl>
        {settingsLinked ? (
          <p className="text-xs text-muted-foreground">
            Change these in{" "}
            <Link href="/quality/settings" className="underline underline-offset-4 hover:text-foreground">
              Quality settings
            </Link>
            .
          </p>
        ) : (
          <p className="text-xs text-muted-foreground">Server administrators change these in the Quality settings.</p>
        )}
      </SettingsSection>
    </>
  );
}

function RecentChecks({ title, description, checks, empty, testId }: { title: string; description: string; checks: RecentCheck[]; empty: string; testId: string }) {
  return (
    <SettingsSection title={title} description={description}>
      {checks.length === 0 ? (
        <p className="text-sm text-muted-foreground" data-testid={testId}>
          {empty}
        </p>
      ) : (
        <ul className="grid gap-1.5" aria-label={title} data-testid={testId}>
          {checks.map((c) => (
            <li key={c.id} className="grid min-w-0 gap-1 rounded-lg border bg-background/40 px-3 py-2">
              <div className="flex min-w-0 flex-wrap items-start gap-2">
                <CheckResultBadge result={c.result} />
                <div className="min-w-0 flex-1">
                  <FileTitle file={c} />
                </div>
                <span className="text-xs text-muted-foreground" title={formatDateTime(c.checked_at)}>
                  {formatRelativeTime(c.checked_at)}
                </span>
              </div>
              <p className="text-xs text-muted-foreground">
                {labelOf(LEVEL_LABELS, c.level)}
                {c.failure ? ` · ${labelOf(FAILURE_LABELS, c.failure)}` : ""}
              </p>
              {c.detail && <p className="text-xs break-words">{c.detail}</p>}
            </li>
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

function VerifyLibraryDialog({ ffmpeg, onClose }: { ffmpeg: boolean; onClose: () => void }) {
  const queryClient = useQueryClient();
  const levels = INTEGRITY_LEVELS.filter((l) => ffmpeg || !DECODE_LEVELS.includes(l));
  const [level, setLevel] = useState<IntegrityLevel>(ffmpeg ? "partial_decode" : "checksum");
  const verify = useMutation({
    mutationFn: () => analysisApi.verifyLibrary(level),
    onSuccess: () => {
      toast.success("Library verification started", { description: "It runs in the background; the Analysis queue shows its progress." });
      void queryClient.invalidateQueries({ queryKey: analysisKeys.all });
      void queryClient.invalidateQueries({ queryKey: qualityKeys.jobs });
      onClose();
    },
    onError: (e) => toast.error(startErrorMessage(e, "Couldn’t start the verification.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !verify.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="verify-library-dialog">
        <DialogHeader>
          <DialogTitle>Verify the library</DialogTitle>
          <DialogDescription>Every present file is checked in the background, a few at a time, within the time and storage limits. Files whose storage doesn’t answer are marked “couldn’t be read”, never damaged. Nothing is changed or deleted.</DialogDescription>
        </DialogHeader>
        <FormField label="Depth" hint={LEVEL_HELP[level]}>
          {(c) => <SelectField {...c} value={level} onValueChange={setLevel} options={levels.map((l) => ({ value: l, label: LEVEL_LABELS[l] }))} />}
        </FormField>
        {!ffmpeg && <p className="text-sm text-muted-foreground">Deeper checks need FFmpeg, which isn’t installed on this server.</p>}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={verify.isPending}>
            Cancel
          </Button>
          <Button onClick={() => verify.mutate()} disabled={verify.isPending}>
            {verify.isPending ? "Starting…" : "Start verification"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
