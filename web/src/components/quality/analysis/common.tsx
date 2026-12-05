"use client";

/**
 * Sonara Quality (Phase 36), QA: pieces the analysis pages and the track's technical part share: badges that say
 * their state in words (never colour alone), a file's title line, the "FFmpeg missing" notice, the manager's verdict
 * dialog and the shared mutations.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  analysisApi,
  analysisKeys,
  AUTHENTICITY_LABELS,
  CHECK_RESULT_LABELS,
  formatConfidence,
  formatLine,
  INTEGRITY_STATUS_LABELS,
  labelOf,
  type Authenticity,
  type CheckResult,
  type QualityFile,
} from "@/lib/quality/analysis";
import { qualityKeys } from "@/lib/quality/api";
import { AUTHENTICITY_VERDICTS, type AuthenticityVerdict, type IntegrityLevel, type IntegrityStatus } from "@/lib/quality/types";

const AUTHENTICITY_TONES: Record<AuthenticityVerdict, Tone> = {
  no_indicators: "good",
  confirmed_by_source: "good",
  possible_lossy_origin: "warning",
  likely_lossy_origin: "warning",
  not_assessable: "neutral",
};

const INTEGRITY_TONES: Record<IntegrityStatus, Tone> = { ok: "good", warnings: "warning", failed: "bad", unavailable: "neutral", unknown: "neutral" };
const RESULT_TONES: Record<CheckResult, Tone> = { ok: "good", warnings: "warning", failed: "bad", unavailable: "neutral", skipped: "neutral" };

export function useCanManageQuality(): boolean {
  return hasPermission(useCurrentUser(), "quality.manage");
}

/** The verdict in words, with the analysis's confidence when it's the analysis's own. */
export function AuthenticityBadge({ authenticity }: { authenticity: Pick<Authenticity, "verdict" | "confidence" | "override"> | null | undefined }) {
  const verdict = authenticity?.verdict ?? null;
  if (!verdict) return <ToneBadge tone="neutral">Not analyzed</ToneBadge>;
  const byPerson = authenticity?.override?.verdict === verdict;
  const confidence = !byPerson && authenticity?.confidence != null && verdict !== "no_indicators" && verdict !== "not_assessable" ? ` · ${formatConfidence(authenticity.confidence)}` : "";
  return (
    <ToneBadge tone={AUTHENTICITY_TONES[verdict] ?? "neutral"}>
      {labelOf(AUTHENTICITY_LABELS, verdict)}
      {confidence}
      {byPerson ? " · set by a person" : ""}
    </ToneBadge>
  );
}

export function IntegrityBadge({ status }: { status: IntegrityStatus }) {
  return <ToneBadge tone={INTEGRITY_TONES[status] ?? "neutral"}>{labelOf(INTEGRITY_STATUS_LABELS, status)}</ToneBadge>;
}

export function CheckResultBadge({ result }: { result: CheckResult }) {
  return <ToneBadge tone={RESULT_TONES[result] ?? "neutral"}>{labelOf(CHECK_RESULT_LABELS, result)}</ToneBadge>;
}

/** A file's recording (a link to its page), artist and format. */
export function FileTitle({ file }: { file: QualityFile }) {
  const title = file.title ?? "A file without a recording";
  return (
    <div className="grid min-w-0 gap-0.5">
      <div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
        {file.track_id ? (
          <Link href={`/tracks/${file.track_id}`} className="min-w-0 truncate text-sm font-medium underline-offset-4 hover:underline focus-visible:underline">
            {title}
          </Link>
        ) : (
          <span className="min-w-0 truncate text-sm font-medium">{title}</span>
        )}
        {file.artist && <span className="min-w-0 truncate text-xs text-muted-foreground">{file.artist}</span>}
      </div>
      <p className="text-xs text-muted-foreground">
        {formatLine(file)}
        {file.primary ? "" : " · other version of the recording"}
        {file.file_status !== "present" ? ` · ${file.file_status}` : ""}
      </p>
    </div>
  );
}

/** Said wherever decoding is needed and the server has no FFmpeg. */
export function FfmpegMissing({ className }: { className?: string }) {
  return (
    <Alert className={className} data-testid="ffmpeg-missing">
      <AlertTriangle aria-hidden />
      <AlertTitle>FFmpeg isn’t installed on this server</AlertTitle>
      <AlertDescription>Analysis, decoding checks and spectrograms need it, so they can’t start until an administrator installs it. Header and checksum checks still work.</AlertDescription>
    </Alert>
  );
}

/** The message for a failed start, with the "FFmpeg missing" case said plainly. */
export function startErrorMessage(error: unknown, fallback: string): string {
  if (isApiError(error) && error.code === "ffmpeg_missing") return "FFmpeg isn’t installed on this server, so this can’t start.";
  return errorMessage(error, fallback);
}

/** Start an analysis or a verification of some of a recording's files; refreshes the recording and the lists. */
export function useAnalysisActions(trackId: UUID | null) {
  const queryClient = useQueryClient();
  const refresh = () => {
    if (trackId) void queryClient.invalidateQueries({ queryKey: qualityKeys.track(trackId) });
    void queryClient.invalidateQueries({ queryKey: qualityKeys.jobs });
    void queryClient.invalidateQueries({ queryKey: analysisKeys.all });
  };
  const analyze = useMutation({
    mutationFn: (ids: UUID[]) => analysisApi.analyze(trackId as UUID, ids),
    onSuccess: () => {
      toast.success("Analysis started", { description: "Results appear here when it finishes." });
      refresh();
    },
    onError: (e) => toast.error(startErrorMessage(e, "Couldn’t start the analysis.")),
  });
  const verify = useMutation({
    mutationFn: ({ ids, level }: { ids: UUID[]; level: IntegrityLevel }) => analysisApi.verify(trackId as UUID, level, ids),
    onSuccess: () => {
      toast.success("Verification started", { description: "Results appear here when it finishes." });
      refresh();
    },
    onError: (e) => toast.error(startErrorMessage(e, "Couldn’t start the verification.")),
  });
  return { analyze, verify };
}

const CLEAR = "clear";

/** A manager records (or clears) a verdict, kept as evidence beside the analysis's own. */
export function VerdictDialog({ audioFileId, title, current, onClose, onSaved }: { audioFileId: UUID; title: string; current: Authenticity | null; onClose: () => void; onSaved?: () => void }) {
  const queryClient = useQueryClient();
  const [verdict, setVerdict] = useState<AuthenticityVerdict | typeof CLEAR>(current?.override?.verdict ?? current?.analysis_verdict ?? "no_indicators");
  const [note, setNote] = useState(current?.override?.note ?? "");
  const save = useMutation({
    mutationFn: () => analysisApi.setAuthenticity(audioFileId, verdict === CLEAR ? null : verdict, note.trim() || null),
    onSuccess: () => {
      toast.success(verdict === CLEAR ? "Your verdict was removed" : "Verdict recorded");
      void queryClient.invalidateQueries({ queryKey: analysisKeys.all });
      void queryClient.invalidateQueries({ queryKey: ["quality", "track"] });
      onSaved?.();
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t record the verdict.")),
  });
  const options = [
    ...AUTHENTICITY_VERDICTS.map((v) => ({ value: v, label: AUTHENTICITY_LABELS[v] })),
    ...(current?.override ? [{ value: CLEAR as typeof CLEAR, label: "Remove my verdict (use the analysis’s)" }] : []),
  ];
  return (
    <Dialog open onOpenChange={(o) => !o && !save.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-lg" data-testid="verdict-dialog">
        <DialogHeader>
          <DialogTitle>Set a verdict for {title}</DialogTitle>
          <DialogDescription>Your verdict counts instead of the analysis’s and is recorded in history as evidence. The analysis’s own verdict is kept. Nothing is deleted or replaced because of either.</DialogDescription>
        </DialogHeader>
        <FormField label="Verdict" hint="“Confirmed genuine by source evidence” is for files whose source you can vouch for, such as your own rip or a purchase.">
          {(c) => <SelectField {...c} value={verdict} onValueChange={setVerdict} options={options} />}
        </FormField>
        <FormField label="Note" optional hint="Up to 1,000 characters, such as where the file came from.">
          {(c) => <Textarea {...c} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} rows={3} />}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={save.isPending}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save verdict"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** A count tile for the summaries (inside a `<dl>`); `href` adds a "Show" link when there's something to show. */
export function CountTile({ label, value, tone, href, testId }: { label: string; value: number | undefined; tone?: "bad" | "warning"; href?: string; testId?: string }) {
  const n = value ?? 0;
  const valueClass = n > 0 && tone === "bad" ? "text-destructive" : n > 0 && tone === "warning" ? "text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning" : "";
  return (
    <div className="grid content-start gap-0.5 rounded-xl border p-3" data-testid={testId}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-2">
        <span className={`text-lg font-semibold tabular-nums ${valueClass}`}>{n.toLocaleString("en-US")}</span>
        {href && n > 0 && (
          <Link href={href} aria-label={`Show ${label.toLowerCase()}`} className="inline-flex min-h-6 items-center text-xs underline underline-offset-4 hover:text-foreground">
            Show
          </Link>
        )}
      </dd>
    </div>
  );
}
