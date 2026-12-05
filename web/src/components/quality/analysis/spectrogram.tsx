"use client";

/**
 * Sonara Quality (Phase 36), QA: a file's spectrogram with segment zoom and its summary in words (so it isn't
 * colour-only). The server never draws in the request: a first request starts a `spectrogram` job and this follows
 * the job, then fetches the cached image. Nothing starts until someone asks for the spectrogram.
 */
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Maximize2, RotateCw, ZoomIn, ZoomOut } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, LoadingRegion } from "@/components/ui/states";
import type { UUID } from "@/lib/api/types";
import {
  analysisKeys,
  canPan,
  canZoomIn,
  fetchSpectrogram,
  isWholeFile,
  jobStatusText,
  pan,
  viewLabel,
  WHOLE_FILE,
  zoomIn,
  zoomOut,
  type SpectralSummary,
  type SpectrogramSize,
  type SpectrogramView,
} from "@/lib/quality/analysis";
import { qualityJobsApi, qualityKeys } from "@/lib/quality/api";
import { QUALITY_JOB_ACTIVE, type QualityJob } from "@/lib/quality/types";

const SIZE: SpectrogramSize = { width: 1200, height: 400 };

type Loaded = { kind: "image"; src: string } | { kind: "job"; job: QualityJob };

function dataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error ?? new Error("Couldn’t read the image."));
    reader.readAsDataURL(blob);
  });
}

async function load(audioFileId: UUID, view: SpectrogramView, signal: AbortSignal): Promise<Loaded> {
  const result = await fetchSpectrogram(audioFileId, view, SIZE, signal);
  return result.kind === "image" ? { kind: "image", src: await dataUrl(result.blob) } : result;
}

export function SpectrogramViewer({ audioFileId, title, durationMs, summary }: { audioFileId: UUID; title: string; durationMs: number | null; summary: SpectralSummary | null }) {
  const [view, setView] = useState<SpectrogramView>(WHOLE_FILE);
  const [attempt, setAttempt] = useState(0);
  const key = [...analysisKeys.spectrogram(audioFileId, view, SIZE), attempt] as const;
  const image = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => load(audioFileId, view, signal),
    staleTime: Infinity,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const started = image.data?.kind === "job" ? image.data.job : null;
  const job = useQuery({
    queryKey: qualityKeys.job(started?.id ?? "none"),
    queryFn: () => qualityJobsApi.get((started as QualityJob).id),
    enabled: started !== null,
    initialData: started ?? undefined,
    // quick while it draws; slowly while it waits for the file's storage (it tries again in half an hour or more)
    refetchInterval: (q) => {
      const state = q.state.data?.state;
      if (!state || !QUALITY_JOB_ACTIVE.includes(state)) return false;
      return state === "waiting" || state === "paused" ? 30_000 : 2_000;
    },
  });
  const current = started ? (job.data ?? started) : null;
  const ready = current?.state === "completed" && current.result.ready === true;
  // the job drew it: fetch the cached image (the job's own answer stays, with its summary of the segment)
  const drawn = useQuery({
    queryKey: [...key, "drawn", started?.id ?? null],
    queryFn: ({ signal }) => load(audioFileId, view, signal),
    enabled: ready,
    staleTime: Infinity,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const shown = image.data?.kind === "image" ? image.data.src : drawn.data?.kind === "image" ? drawn.data.src : null;

  const duration = durationMs ?? 0;
  const segmentSummary = current?.result.summary as SpectralSummary | undefined;
  const words = !isWholeFile(view) && segmentSummary?.text ? segmentSummary.text : summary?.text;
  const describedAs = `Spectrogram of ${title}, ${viewLabel(view, durationMs)}. Time runs left to right, frequency bottom to top, brighter is louder.${words ? ` ${words}` : ""}`;
  const failedError = image.error ?? drawn.error;

  let body;
  if (image.isPending) {
    body = (
      <LoadingRegion label="Loading the spectrogram">
        <Skeleton className="aspect-[3/1] w-full rounded-lg" />
      </LoadingRegion>
    );
  } else if (failedError) {
    body = <ErrorState error={failedError} title="Couldn’t load the spectrogram" onRetry={() => setAttempt((n) => n + 1)} />;
  } else if (shown) {
    body = (
      // eslint-disable-next-line @next/next/no-img-element -- a PNG Sonara drew, held as a data URL
      <img src={shown} alt={describedAs} className="h-auto w-full rounded-lg border bg-black" width={SIZE.width} height={SIZE.height} data-testid="spectrogram-image" />
    );
  } else if (current && (current.state === "failed" || current.state === "cancelled" || (current.state === "completed" && !ready))) {
    const message =
      current.state === "completed" ? String(current.result.unavailable ?? "The file couldn’t be read, so the spectrogram wasn’t drawn.") : (current.error ?? "The spectrogram couldn’t be drawn.");
    body = (
      <div role="alert" className="flex flex-col items-start gap-2 rounded-lg border p-3 text-sm" data-testid="spectrogram-failed">
        <p>{message}</p>
        <Button variant="outline" size="sm" onClick={() => setAttempt((n) => n + 1)}>
          <RotateCw aria-hidden /> Try again
        </Button>
      </div>
    );
  } else {
    body = (
      <div role="status" aria-live="polite" className="grid gap-2" data-testid="spectrogram-pending">
        <Skeleton className="aspect-[3/1] w-full rounded-lg" />
        <p className="text-xs text-muted-foreground">{current && !ready ? jobStatusText(current) : "Drawing the spectrogram…"}</p>
      </div>
    );
  }

  return (
    <div className="grid min-w-0 gap-2" data-testid="spectrogram">
      <div className="flex min-w-0 flex-wrap items-center gap-1" role="group" aria-label="Spectrogram zoom">
        <span className="mr-auto text-xs text-muted-foreground" aria-live="polite" data-testid="spectrogram-range">
          Showing {viewLabel(view, durationMs)}
        </span>
        <Button variant="ghost" size="sm" onClick={() => setView((v) => pan(v, duration, -1))} disabled={!canPan(view, duration, -1)}>
          <ChevronLeft aria-hidden /> Earlier
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setView((v) => pan(v, duration, 1))} disabled={!canPan(view, duration, 1)}>
          Later <ChevronRight aria-hidden />
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setView((v) => zoomIn(v, duration))} disabled={!canZoomIn(view, duration)}>
          <ZoomIn aria-hidden /> Zoom in
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setView((v) => zoomOut(v, duration))} disabled={isWholeFile(view)}>
          <ZoomOut aria-hidden /> Zoom out
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setView(WHOLE_FILE)} disabled={isWholeFile(view)}>
          <Maximize2 aria-hidden /> Whole file
        </Button>
      </div>
      {body}
      {words && (
        <p className="text-sm" data-testid="spectrogram-summary">
          <span className="font-medium">{isWholeFile(view) || !segmentSummary?.text ? "In words: " : "This segment in words: "}</span>
          {words}
        </p>
      )}
    </div>
  );
}
