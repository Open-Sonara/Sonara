"use client";

/**
 * Sonara Visualizer (Phase 44): the timeline editor's preview. Shown only when somebody opens it (the engine comes then);
 * it plays the document being edited at the editor's position, from the song's stored analysis, and can save a picture or
 * a clip of what it shows.
 */
import { Camera, Loader2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { CaptureDialog } from "@/components/visualizer/capture/capture-dialog";
import type { CaptureSource } from "@/lib/viz-app/capture/record";
import { stageFonts } from "@/lib/viz-app/media";
import { isPending, type StoredAnalysisAnswer, type AnalysisPending } from "@/lib/viz-app/timelines/api";
import type { PreviewClock, TimelinePreview } from "@/lib/viz-app/timelines/preview-stage";
import type { PresetRef } from "@/lib/viz-app/types";
import { Button } from "@/components/ui/button";
import type { Backend, SafetySettings, StageStatus, TimelineDocument } from "@/lib/visualizer";

export interface PreviewTrack {
  id: string;
  title: string;
  artist: string;
  album: string | null;
  durationS: number;
  artworkUrl: string | null;
}

function loadImage(url: string): Promise<HTMLImageElement | null> {
  return new Promise((done) => {
    const img = new Image();
    img.decoding = "async";
    img.onload = () => done(img);
    img.onerror = () => done(null);
    img.src = url;
  });
}

export function TimelinePreviewPanel({
  doc,
  track,
  clock,
  analysis,
  analysisReason,
  startPreset,
  safety,
  backend,
}: {
  doc: TimelineDocument;
  track: PreviewTrack;
  clock: PreviewClock;
  analysis: StoredAnalysisAnswer | AnalysisPending | undefined;
  analysisReason: string | null;
  startPreset: PresetRef;
  safety: Partial<SafetySettings> | null;
  backend: Backend | "auto";
}) {
  const box = useRef<HTMLDivElement>(null);
  const handle = useRef<TimelinePreview | null>(null);
  const [status, setStatus] = useState<StageStatus | null>(null);
  const [preset, setPreset] = useState<{ name: string | null; problem: string | null } | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [capturing, setCapturing] = useState(false);
  const [media, setMedia] = useState<CaptureSource["media"]>({});
  const latest = useRef({ doc, analysis, analysisReason, startPreset });
  useEffect(() => {
    latest.current = { doc, analysis, analysisReason, startPreset };
  });

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    let gone = false;
    void (async () => {
      try {
        const [{ openTimelinePreview }, fonts, artwork] = await Promise.all([
          import("@/lib/viz-app/timelines/preview-stage"),
          stageFonts(document.body, 1500),
          track.artworkUrl ? loadImage(track.artworkUrl) : Promise.resolve(null),
        ]);
        if (gone) return;
        const stageMedia: CaptureSource["media"] = {
          track: { id: track.id, title: track.title, artist: track.artist, album: track.album, durationS: track.durationS },
          artwork,
          artworkUrl: track.artworkUrl,
          fonts,
        };
        setMedia(stageMedia);
        const now = latest.current;
        const opened = await openTimelinePreview(el, {
          trackId: track.id,
          clock,
          timeline: now.doc,
          startPreset: now.startPreset,
          safety,
          backend,
          media: stageMedia,
          onStatus: (s) => !gone && setStatus(s),
          onPreset: (_ref, name, problem) => !gone && setPreset({ name, problem }),
        });
        if (gone) {
          opened.dispose();
          return;
        }
        handle.current = opened;
        const a = latest.current.analysis;
        opened.setAnalysis(a && !isPending(a) ? a : null, latest.current.analysisReason);
      } catch {
        if (!gone) setFailed("The preview couldn’t start in this browser.");
      }
    })();
    return () => {
      gone = true;
      handle.current?.dispose();
      handle.current = null;
    };
    // The preview is made once per song; the document, analysis and start preset reach it below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [track.id]);

  useEffect(() => {
    const timer = setTimeout(() => handle.current?.setTimeline(doc), 120);
    return () => clearTimeout(timer);
  }, [doc]);
  useEffect(() => {
    handle.current?.setAnalysis(analysis && !isPending(analysis) ? analysis : null, analysisReason);
  }, [analysis, analysisReason]);
  useEffect(() => {
    handle.current?.setStartPreset(startPreset);
  }, [startPreset]);

  const source = (): CaptureSource | null => {
    const h = handle.current;
    if (!h) return null;
    return {
      stage: h.stage,
      hub: h.hub,
      preset: h.shown,
      palette: h.palette,
      timeline: doc,
      safety: h.safety,
      media,
      title: track.title,
      backend: h.backend,
      lite: status?.lite ?? null,
      // The dialog covers the preview: it rests while a clip records.
      rest: () => {
        h.stage.pause();
        return () => h.stage.resume();
      },
    };
  };

  const stopped = status?.state === "stopped" ? (status.reason ?? "The preview stopped.") : null;
  const basis = analysis === undefined ? "Getting the song’s stored analysis…" : analysis && !isPending(analysis) ? "From stored analysis" : (analysisReason ?? "The song is being prepared: the picture moves once it’s ready.");
  const label = `Preview: ${preset?.name ?? "loading"}${preset?.problem ? `. ${preset.problem}` : ""}`;
  return (
    <div className="grid gap-2" data-testid="viz-timeline-preview">
      <div ref={box} role="img" aria-label={label} className="relative aspect-video w-full overflow-hidden rounded-xl border bg-black">
        {!status && !failed && (
          <span className="absolute inset-0 grid place-items-center text-sm text-white/80">
            <Loader2 aria-hidden className="size-5 animate-spin motion-reduce:animate-none" />
          </span>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">{preset?.name ?? "…"}</span>
        <span>{basis}</span>
        {(failed || stopped || preset?.problem) && (
          <span role="status" className="text-destructive">
            {failed ?? stopped ?? preset?.problem}
          </span>
        )}
        <Button size="sm" variant="ghost" className="ml-auto" onClick={() => setCapturing(true)} disabled={!status || Boolean(failed)} data-testid="viz-timeline-capture">
          <Camera aria-hidden /> Save a picture or clip
        </Button>
      </div>
      <CaptureDialog open={capturing} onOpenChange={setCapturing} source={source} />
    </div>
  );
}
