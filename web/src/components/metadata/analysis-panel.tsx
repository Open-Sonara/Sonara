"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioWaveform, Puzzle, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { modulesApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { analysisRows, analyzeErrorMessage, notIncludedLabel } from "@/lib/metadata/analysis";
import { conflictText, formatAnalysisValue, moduleAnalysisRows } from "@/lib/modules/analysis";
import { coveredPart } from "@/lib/player/waveform";
import { cn } from "@/lib/utils";
import { formatDateTime, formatDuration } from "@/lib/utils/format";
import { useCanEditMetadata, useRefreshCatalog } from "./use-metadata-actions";

/** Measured audio features for a track (everyone), with "Analyze now" for editors. */
export function AnalysisPanel({ trackId }: { trackId: string }) {
  const queryClient = useQueryClient();
  const refresh = useRefreshCatalog();
  const canEdit = useCanEditMetadata();
  const [problem, setProblem] = useState<string | null>(null);
  const analysis = useQuery({ queryKey: queryKeys.trackAnalysis(trackId), queryFn: () => tracksApi.analysis(trackId) });
  const analyze = useMutation({
    mutationFn: () => tracksApi.analyze(trackId),
    onSuccess: (result) => {
      setProblem(null);
      queryClient.setQueryData(queryKeys.trackAnalysis(trackId), result);
      void refresh();
      toast.success(result.features?.status === "failed" ? "The file couldn’t be analyzed" : "Analysis finished");
    },
    onError: (error) => setProblem(analyzeErrorMessage(isApiError(error) ? error.status : undefined, errorMessage(error))),
  });

  if (analysis.isPending) return <Skeleton className="h-48" />;
  if (analysis.isError) return <ErrorState error={analysis.error} title="Couldn’t load the analysis" onRetry={() => void analysis.refetch()} />;
  const f = analysis.data.features;

  return (
    <div className="grid min-w-0 gap-4" data-testid="analysis-panel">
      <p className="text-xs text-muted-foreground">Measured locally from the audio file with FFmpeg; nothing is sent anywhere.</p>
      <FormAlert>{problem}</FormAlert>
      {!f ? (
        <EmptyState
          icon={AudioWaveform}
          title="Not analyzed yet"
          description="The background analysis works through the library a file at a time. This track hasn’t had its turn yet."
        />
      ) : f.status === "failed" ? (
        <div role="status" className="rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm">
          <p className="font-medium">This file couldn’t be analyzed.</p>
          {f.error && <p className="mt-1 break-words text-xs text-muted-foreground">{f.error}</p>}
          <p className="mt-1 text-xs text-muted-foreground">It isn’t retried until the file or the analyzer changes.</p>
        </div>
      ) : (
        <>
          <dl className="grid min-w-0 grid-cols-1 gap-px overflow-hidden rounded-xl border bg-border sm:grid-cols-3" data-testid="analysis-values">
            {analysisRows(f).map((row) => (
              <div key={row.label} className="grid min-w-0 gap-0.5 bg-card px-3 py-2.5">
                <dt className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  {row.label}
                  {row.estimate && <span className="rounded-full border px-1.5 text-[0.6rem] font-medium uppercase tracking-wide">Estimate</span>}
                </dt>
                <dd className={cn("truncate font-mono text-sm", row.value === "—" && "text-muted-foreground")} title={row.hint}>
                  {row.value}
                </dd>
              </div>
            ))}
          </dl>
          {coveredPart(f) < 1 && (
            <p className="text-xs text-muted-foreground" data-testid="analysis-covers">
              Measured from the first {formatDuration((f.covers_ms ?? 0) / 1000)} of {formatDuration((f.duration_ms ?? 0) / 1000)}. The rest wasn’t analyzed.
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            Energy and danceability are rough estimates from loudness, tempo and rhythm, not measurements.
            {f.analyzed_at && ` Analyzed ${formatDateTime(f.analyzed_at)} (analyzer v${f.analyzer_version}).`}
            {f.stale && " The file or analyzer changed since; it will be analyzed again."}
          </p>
        </>
      )}
      {f && f.not_included.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Not available in this build: {f.not_included.map(notIncludedLabel).join(", ")} (they need machine-learning models Sonara doesn’t ship).
        </p>
      )}
      <ModuleAnalysisResults trackId={trackId} />
      {canEdit && (
        <div>
          <Button type="button" variant="outline" onClick={() => analyze.mutate()} disabled={analyze.isPending}>
            <RefreshCw className={cn(analyze.isPending && "animate-spin")} aria-hidden /> {analyze.isPending ? "Analyzing…" : f ? "Analyze again" : "Analyze now"}
          </Button>
        </div>
      )}
    </div>
  );
}

/**
 * What audio analysis modules stored for the track (`analysis:write`), each labelled with its module. Sonara's own
 * values above stay the ones Sonara uses; where a module disagrees, that's said, not resolved silently.
 */
function ModuleAnalysisResults({ trackId }: { trackId: string }) {
  const results = useQuery({ queryKey: ["modules", "analysis", trackId], queryFn: () => modulesApi.analysisResults(trackId), retry: false });
  const items = results.data?.items ?? [];
  if (items.length === 0) return null;
  return (
    <section className="grid min-w-0 gap-3" aria-labelledby={`module-analysis-${trackId}`} data-testid="module-analysis">
      <h3 id={`module-analysis-${trackId}`} className="text-sm font-semibold">
        From modules
      </h3>
      {items.map((r) => (
        <div key={r.module_id} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="module-analysis-result">
          <p className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-sm">
            <Puzzle className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
            <span className="font-medium">{r.module}</span>
            <span className="text-xs text-muted-foreground">
              version {r.module_version} · {formatDateTime(r.updated_at)}
            </span>
          </p>
          {moduleAnalysisRows(r.values).length > 0 && (
            <dl className="grid min-w-0 grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-3">
              {moduleAnalysisRows(r.values).map((row) => (
                <div key={row.field} className="grid min-w-0 gap-0.5">
                  <dt className="text-xs text-muted-foreground">{row.label}</dt>
                  <dd className="truncate font-mono text-sm">{row.value}</dd>
                </div>
              ))}
            </dl>
          )}
          {r.values.labels && r.values.labels.length > 0 && (
            <ul className="flex flex-wrap gap-1" aria-label={`Labels from ${r.module}`}>
              {r.values.labels.map((label) => (
                <li key={label} className="rounded-full border px-2 py-px text-xs">
                  {label}
                </li>
              ))}
            </ul>
          )}
          {r.values.extra && Object.keys(r.values.extra).length > 0 && (
            <p className="text-xs text-muted-foreground break-words">
              {Object.entries(r.values.extra)
                .map(([k, v]) => `${k}: ${formatAnalysisValue(k, v)}`)
                .join(" · ")}
            </p>
          )}
          {r.conflicts.length > 0 && (
            <ul className="grid gap-0.5 text-xs text-muted-foreground" aria-label="Where it disagrees with Sonara">
              {r.conflicts.map((c) => (
                <li key={c.field}>{conflictText(c)}</li>
              ))}
            </ul>
          )}
        </div>
      ))}
      <p className="text-xs text-muted-foreground">Modules send these results themselves. Sonara keeps them apart from its own analysis and never replaces its own values with them.</p>
    </section>
  );
}

/** "Audio analysis" from the track menu, for anyone who can browse. */
export function AnalysisDialog({ trackId, title, open, onOpenChange }: { trackId: string; title: string; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="analysis-dialog">
        <DialogHeader>
          <DialogTitle>Audio analysis</DialogTitle>
          <DialogDescription className="truncate">{title}</DialogDescription>
        </DialogHeader>
        {open && <AnalysisPanel trackId={trackId} />}
      </DialogContent>
    </Dialog>
  );
}
