"use client";

/**
 * Sonara Quality (Phase 36), QA: the recording's technical quality (actual codec, sample rate, bit depth, bitrate with
 * provenance), integrity, authenticity with its uncertainty spelled out, loudness, diagnostics and the spectrogram
 * with zoom and a text summary; actions Analyze and Verify integrity. Owned by QA.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { AudioLines, ChevronDown, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { AuthenticityBadge, FfmpegMissing, IntegrityBadge, useAnalysisActions, VerdictDialog } from "@/components/quality/analysis/common";
import { SpectrogramViewer } from "@/components/quality/analysis/spectrogram";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { UUID } from "@/lib/api/types";
import {
  analysisApi,
  analysisKeys,
  ANALYSIS_JOB_KINDS,
  AUTHENTICITY_LABELS,
  authenticityExplanation,
  DECODE_LEVELS,
  DIAGNOSTIC_LABELS,
  FAILURE_LABELS,
  formatBitDepth,
  formatBitrate,
  formatChannels,
  formatLevel,
  formatMs,
  formatSampleRate,
  INTEGRITY_STATUS_HELP,
  jobStatusText,
  labelOf,
  LEVEL_HELP,
  LEVEL_LABELS,
  PROVENANCE_LABELS,
  SEVERITY_LABELS,
  SIGNAL_LABELS,
  type Diagnostic,
  type Technical as TechnicalData,
  type TechnicalFact,
  type TechnicalFile,
} from "@/lib/quality/analysis";
import { qualityJobsApi, qualityKeys } from "@/lib/quality/api";
import { INTEGRITY_LEVELS, QUALITY_JOB_ACTIVE, type QualityJob } from "@/lib/quality/types";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import type { QualityPart, QualityPartProps } from "./types";

const SEVERITY_ORDER: Record<string, number> = { error: 0, warning: 1, advisory: 2 };

function runningJobs(jobs: QualityJob[] | undefined): QualityJob[] {
  return (jobs ?? []).filter((j) => j.kind !== "spectrogram" && ANALYSIS_JOB_KINDS.includes(j.kind) && QUALITY_JOB_ACTIVE.includes(j.state));
}

function TechnicalPart({ trackId, title }: QualityPartProps) {
  const listParams = { track_id: trackId, active: true };
  const jobs = useQuery({
    queryKey: qualityKeys.jobList(listParams),
    queryFn: () => qualityJobsApi.list(listParams),
    // quick while one works; slowly while they wait for the file's storage or a window
    refetchInterval: (q) => {
      const active = runningJobs(q.state.data?.items);
      if (active.length === 0) return false;
      return active.every((j) => j.state === "waiting" || j.state === "paused") ? 30_000 : 3_000;
    },
  });
  const running = runningJobs(jobs.data?.items);
  // The running jobs are part of the key: when one finishes the part fetches again (even without live updates).
  const technical = useQuery({
    queryKey: [...analysisKeys.technical(trackId), running.map((j) => j.id).join(",")],
    queryFn: () => analysisApi.technical(trackId),
    placeholderData: keepPreviousData,
  });

  if (technical.isPending) return <Skeleton className="h-40" />;
  if (technical.isError) return <ErrorState error={technical.error} title="Couldn’t load the technical details" onRetry={() => void technical.refetch()} />;
  const data = technical.data;
  if (data.files.length === 0) return <p className="text-sm text-muted-foreground">This recording has no audio files.</p>;
  const [first, ...others] = data.files;
  return (
    <div className="grid min-w-0 gap-3" data-testid="quality-technical">
      {!data.ffmpeg && <FfmpegMissing />}
      {running.length > 0 && (
        <ul className="grid gap-1" aria-label="Running" data-testid="technical-jobs">
          {running.map((j) => (
            <li key={j.id} role="status" className="text-xs text-muted-foreground">
              {jobStatusText(j)}
            </li>
          ))}
        </ul>
      )}
      <FileCard file={first} data={data} trackId={trackId} title={title} busy={running.length > 0} />
      {others.length > 0 && (
        <details className="group grid gap-3 rounded-xl border p-3">
          <summary className="flex min-h-6 cursor-pointer items-center gap-1 text-sm font-medium">
            <ChevronDown className="size-4 transition-transform group-open:rotate-180" aria-hidden />
            Other files of this recording ({others.length})
          </summary>
          <div className="mt-3 grid gap-3">
            {others.map((f) => (
              <FileCard key={f.audio_file_id} file={f} data={data} trackId={trackId} title={title} busy={running.length > 0} />
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

function Provenance({ fact }: { fact: TechnicalFact<unknown> | undefined }) {
  if (!fact || fact.value == null || fact.provenance === "unknown") return null;
  return <span className="text-xs font-normal text-muted-foreground"> ({labelOf(PROVENANCE_LABELS, fact.provenance).toLowerCase()})</span>;
}

function Row({ label, value, fact, testId }: { label: string; value: string; fact?: TechnicalFact<unknown>; testId?: string }) {
  return (
    <div className="flex min-w-0 justify-between gap-3 py-0.5" data-testid={testId}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-right font-medium break-words">
        {value}
        {value !== "—" && <Provenance fact={fact} />}
      </dd>
    </div>
  );
}

function losslessText(file: TechnicalFile): string {
  const lossless = file.facts.lossless?.value;
  if (lossless == null) return "—";
  if (!lossless) return "No";
  const basis = file.facts.lossless_basis;
  return basis === "decoded" ? "Yes, confirmed by decoding" : basis === "header" ? "Yes, by its header" : "Yes, by its codec";
}

function FileCard({ file, data, trackId, title, busy }: { file: TechnicalFile; data: TechnicalData; trackId: UUID; title: string; busy: boolean }) {
  const f = file.facts;
  const a = file.analysis;
  const m = a.measured;
  const [showSpectrogram, setShowSpectrogram] = useState(false);
  const [deciding, setDeciding] = useState(false);
  const { analyze, verify } = useAnalysisActions(trackId);
  const levels = INTEGRITY_LEVELS.filter((l) => data.ffmpeg || !DECODE_LEVELS.includes(l));
  const actionable = file.status !== "missing";
  const codec = f.codec?.value ? `${String(f.codec.value).toUpperCase()}${f.codec_profile?.value ? ` (${String(f.codec_profile.value)})` : ""}` : file.codec.toUpperCase();
  const integrity = file.integrity;
  const latest = integrity.latest;
  const diagnostics = [...a.diagnostics].sort((x, y) => (SEVERITY_ORDER[x.severity] ?? 3) - (SEVERITY_ORDER[y.severity] ?? 3));
  const headingId = `technical-${file.audio_file_id}`;

  return (
    <article aria-labelledby={headingId} className="grid min-w-0 gap-4 rounded-xl border bg-card p-3" data-testid="technical-file">
      <header className="flex min-w-0 flex-wrap items-center gap-2">
        <h4 id={headingId} className="text-sm font-semibold">
          {file.primary ? "Primary file" : "Other file"} · {codec}
        </h4>
        {file.status !== "present" && <ToneBadge tone={file.status === "unreadable" ? "bad" : "neutral"}>{file.status}</ToneBadge>}
        <AnalysisState file={file} />
      </header>

      <div className="grid min-w-0 gap-4 lg:grid-cols-2">
        <section aria-label="Technical details" className="grid content-start gap-1">
          <h5 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Technical details</h5>
          <dl className="grid text-sm" data-testid="technical-facts">
            <Row label="Codec" value={codec} fact={f.codec} />
            <Row label="Container" value={f.container?.value ? String(f.container.value) : file.container} fact={f.container} />
            <Row label="Sample rate" value={formatSampleRate(f.sample_rate_hz?.value)} fact={f.sample_rate_hz} testId="fact-sample-rate" />
            <Row label="Bit depth" value={formatBitDepth(f.bit_depth?.value, f.effective_bit_depth?.value)} fact={f.effective_bit_depth?.value ? f.effective_bit_depth : f.bit_depth} />
            <Row label="Bitrate" value={formatBitrate(f.bitrate_kbps?.value, f.bitrate_mode?.value)} fact={f.bitrate_kbps} />
            <Row label="Channels" value={formatChannels(f.channels?.value, f.channel_layout?.value)} fact={f.channels} />
            <Row label="Length" value={f.duration_ms?.value != null ? formatMs(f.duration_ms.value) : "—"} fact={f.duration_ms} />
            <Row label="Size" value={formatBytes(f.size_bytes?.value)} fact={f.size_bytes} />
            <Row label="Lossless" value={losslessText(file)} />
            {f.encoder?.value ? <Row label="Encoder" value={String(f.encoder.value)} fact={f.encoder} /> : null}
          </dl>
          <p className="text-xs text-muted-foreground">Measured values come from decoding the file; claimed ones from its tags and headers; estimated ones are worked out from other values.</p>
        </section>

        <div className="grid content-start gap-4">
          <section aria-label="Integrity" className="grid gap-1" data-testid="technical-integrity">
            <h5 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Integrity</h5>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <IntegrityBadge status={integrity.status} />
              {integrity.level && (
                <span className="text-xs text-muted-foreground">
                  {labelOf(LEVEL_LABELS, integrity.level)} check
                  {integrity.checked_at ? (
                    <>
                      {" "}
                      <span title={formatDateTime(integrity.checked_at)}>{formatRelativeTime(integrity.checked_at)}</span>
                    </>
                  ) : null}
                </span>
              )}
            </div>
            <p className="text-xs text-muted-foreground">{INTEGRITY_STATUS_HELP[integrity.status]}</p>
            {latest && latest.result !== "ok" && (
              <p className="text-xs break-words">
                {latest.failure ? <span className="font-medium">{labelOf(FAILURE_LABELS, latest.failure)}: </span> : null}
                {latest.detail ?? ""}
              </p>
            )}
          </section>

          <section aria-label="Authenticity" className="grid gap-1" data-testid="technical-authenticity">
            <h5 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Authenticity</h5>
            <div className="flex flex-wrap items-center gap-2">
              <AuthenticityBadge authenticity={a.authenticity} />
            </div>
            <p className="text-xs text-muted-foreground">{authenticityExplanation(a.authenticity)}</p>
            {a.authenticity && a.authenticity.signals.length > 0 && (
              <ul className="grid gap-1 text-xs" aria-label="Signals">
                {a.authenticity.signals.map((s, i) => (
                  <li key={`${s.code}-${i}`} className={cn("rounded-lg bg-muted/50 px-2 py-1", s.weight === 0 && "text-muted-foreground")}>
                    <span className="font-medium">{labelOf(SIGNAL_LABELS, s.code)}</span>
                    {s.weight > 0 ? ` (weight ${Math.round(s.weight * 100)}%)` : " (reported, weighs nothing)"}: {s.message}
                  </li>
                ))}
              </ul>
            )}
            {a.authenticity?.override && (
              <p className="text-xs text-muted-foreground">
                The analysis said: {a.authenticity.analysis_verdict ? labelOf(AUTHENTICITY_LABELS, a.authenticity.analysis_verdict) : "nothing yet"}.
                {a.authenticity.override.note ? ` Note: “${a.authenticity.override.note}”` : ""}
              </p>
            )}
            {data.can_manage && a.status !== "missing" && (
              <div>
                <Button variant="outline" size="sm" onClick={() => setDeciding(true)}>
                  Set verdict
                </Button>
              </div>
            )}
          </section>
        </div>
      </div>

      {m.integrated_lufs != null || m.sample_peak_dbfs != null ? (
        <section aria-label="Loudness" className="grid gap-1" data-testid="technical-loudness">
          <h5 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Loudness</h5>
          <dl className="grid gap-x-6 text-sm sm:grid-cols-2">
            <Row label="Integrated loudness" value={formatLevel(m.integrated_lufs, "LUFS")} />
            <Row label="Loudness range" value={formatLevel(m.loudness_range_lu, "LU")} />
            <Row label="True peak" value={formatLevel(m.true_peak_dbtp, "dBTP")} />
            <Row label="Sample peak" value={formatLevel(m.sample_peak_dbfs, "dBFS")} />
          </dl>
          <p className="text-xs text-muted-foreground">Measured to EBU R128 (ITU-R BS.1770). Sonara never normalizes or changes the file because of these values.</p>
        </section>
      ) : null}

      {a.status === "ok" && (
        <section aria-label="Diagnostics" className="grid gap-1" data-testid="technical-diagnostics">
          <h5 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Diagnostics</h5>
          {diagnostics.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing to report.</p>
          ) : (
            <ul className="grid gap-1 text-sm">
              {diagnostics.map((d, i) => (
                <DiagnosticRow key={`${d.code}-${i}`} d={d} />
              ))}
            </ul>
          )}
          <p className="text-xs text-muted-foreground">Observations aren’t defects: silence, mono or a loud master can be intentional. Nothing is repaired automatically.</p>
        </section>
      )}

      {data.ffmpeg && file.status === "present" && (
        <section aria-label="Spectrogram" className="grid gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h5 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Spectrogram</h5>
            <Button variant="ghost" size="sm" aria-expanded={showSpectrogram} onClick={() => setShowSpectrogram((v) => !v)}>
              <AudioLines aria-hidden /> {showSpectrogram ? "Hide spectrogram" : "Show spectrogram"}
            </Button>
          </div>
          {showSpectrogram ? (
            <SpectrogramViewer audioFileId={file.audio_file_id} title={title} durationMs={m.duration_ms ?? f.duration_ms?.value ?? null} summary={a.spectral.summary ?? null} />
          ) : a.spectral.summary?.text ? (
            <p className="text-sm" data-testid="spectrum-summary">
              <span className="font-medium">In words: </span>
              {a.spectral.summary.text}
            </p>
          ) : null}
        </section>
      )}

      {actionable && (
        <div className="flex flex-wrap gap-2" data-testid="technical-actions">
          <Button variant="outline" size="sm" disabled={!data.ffmpeg || busy || analyze.isPending} onClick={() => analyze.mutate([file.audio_file_id])}>
            <AudioLines aria-hidden /> {a.status === "missing" ? "Analyze" : "Analyze again"}
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" disabled={busy || verify.isPending}>
                <ShieldCheck aria-hidden /> Verify integrity <ChevronDown aria-hidden />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="w-72">
              <DropdownMenuLabel>How deep</DropdownMenuLabel>
              {levels.map((level) => (
                <DropdownMenuItem key={level} onSelect={() => verify.mutate({ ids: [file.audio_file_id], level })} className="grid items-start gap-0.5">
                  <span className="font-medium">
                    {LEVEL_LABELS[level]}
                    {level === "full_decode" ? " (recommended)" : ""}
                  </span>
                  <span className="text-xs text-muted-foreground">{LEVEL_HELP[level]}</span>
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      {deciding && <VerdictDialog audioFileId={file.audio_file_id} title={title} current={a.authenticity} onClose={() => setDeciding(false)} />}
    </article>
  );
}

function AnalysisState({ file }: { file: TechnicalFile }) {
  const a = file.analysis;
  if (a.status === "missing") return <span className="text-xs text-muted-foreground">Not analyzed yet</span>;
  if (a.status === "deferred")
    return (
      <span className="text-xs text-muted-foreground" title={a.error ?? undefined}>
        Couldn’t be read for analysis; Sonara tries again later
      </span>
    );
  if (a.status === "failed") return <span className="text-xs break-words text-muted-foreground">Analysis failed{a.error ? `: ${a.error}` : ""}</span>;
  return (
    <span className="text-xs text-muted-foreground" title={formatDateTime(a.analyzed_at)}>
      Analyzed {formatRelativeTime(a.analyzed_at)}
      {a.current ? "" : " · an older analysis: analyze again for current results"}
    </span>
  );
}

function DiagnosticRow({ d }: { d: Diagnostic }) {
  return (
    <li className="grid gap-0.5 rounded-lg bg-muted/50 px-2 py-1">
      <span>
        <ToneBadge tone={d.severity === "error" ? "bad" : d.severity === "warning" ? "warning" : "neutral"}>{labelOf(SEVERITY_LABELS, d.severity)}</ToneBadge>{" "}
        <span className="font-medium">{labelOf(DIAGNOSTIC_LABELS, d.code)}</span>
      </span>
      <span className="text-xs text-muted-foreground">{d.message}</span>
    </li>
  );
}

export const Technical: QualityPart = { available: true, heading: "Technical quality", Component: TechnicalPart };
