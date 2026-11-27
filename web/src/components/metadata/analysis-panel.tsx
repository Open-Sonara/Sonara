"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioWaveform, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { analysisRows, analyzeErrorMessage, notIncludedLabel } from "@/lib/metadata/analysis";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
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
